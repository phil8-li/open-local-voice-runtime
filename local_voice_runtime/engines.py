"""Engine probing, selection, and adapters for offline local ASR backends.

Selection never downloads models and never loads weights. All returned engine
factories are module-level ``functools.partial`` callables so process isolation
can pickle them.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
import importlib.util
import os
from pathlib import Path
import platform
import sys
from typing import Any

from local_voice import SegmentRecognizer, TimedWord, VOICE_STREAM_MAX_TEXT_BYTES

from .contracts import (
    Engine,
    EngineError,
    EngineFactory,
    EngineInfo,
    MAX_UTTERANCE_SECONDS,
    Recognition,
    RecognitionRequest,
    SAMPLE_RATE,
)
from .mlx_qwen import (
    INSTALL_MLX,
    QWEN_LANGUAGES,
    QwenMlxEngine,
    _NAME_TO_ISO,
    _normalize_iso,
    validate_phrases,
)
from .sherpa_onnx import (
    DOWNLOAD_SHERPA_DEFAULT,
    INSTALL_NUMPY,
    INSTALL_SHERPA,
    SHERPA_BILINGUAL_LANGUAGES,
    SHERPA_MODELS,
    SHERPA_REPOS,
    SHERPA_SENSEVOICE_LANGUAGES,
    SherpaOnnxEngine,
    _make_engine_info,
    inspect_sherpa_model_dir,
    resolve_sherpa_snapshot as _resolve_sherpa_snapshot,
)

# All 99 ISO language codes accepted by faster-whisper / WhisperTokenizer.
WHISPER_LANGUAGES: tuple[str, ...] = (
    "af",
    "am",
    "ar",
    "as",
    "az",
    "ba",
    "be",
    "bg",
    "bn",
    "bo",
    "br",
    "bs",
    "ca",
    "cs",
    "cy",
    "da",
    "de",
    "el",
    "en",
    "es",
    "et",
    "eu",
    "fa",
    "fi",
    "fo",
    "fr",
    "gl",
    "gu",
    "ha",
    "haw",
    "he",
    "hi",
    "hr",
    "ht",
    "hu",
    "hy",
    "id",
    "is",
    "it",
    "ja",
    "jw",
    "ka",
    "kk",
    "km",
    "kn",
    "ko",
    "la",
    "lb",
    "ln",
    "lo",
    "lt",
    "lv",
    "mg",
    "mi",
    "mk",
    "ml",
    "mn",
    "mr",
    "ms",
    "mt",
    "my",
    "ne",
    "nl",
    "nn",
    "no",
    "oc",
    "pa",
    "pl",
    "ps",
    "pt",
    "ro",
    "ru",
    "sa",
    "sd",
    "si",
    "sk",
    "sl",
    "sn",
    "so",
    "sq",
    "sr",
    "su",
    "sv",
    "sw",
    "ta",
    "te",
    "tg",
    "th",
    "tk",
    "tl",
    "tr",
    "tt",
    "uk",
    "ur",
    "uz",
    "vi",
    "yi",
    "yo",
    "yue",
    "zh",
)

_WHISPER_NAME_TO_ISO: dict[str, str] = {
    **_NAME_TO_ISO,
    "afrikaans": "af",
    "albanian": "sq",
    "amharic": "am",
    "armenian": "hy",
    "assamese": "as",
    "azerbaijani": "az",
    "bashkir": "ba",
    "basque": "eu",
    "belarusian": "be",
    "bengali": "bn",
    "bosnian": "bs",
    "breton": "br",
    "bulgarian": "bg",
    "burmese": "my",
    "catalan": "ca",
    "croatian": "hr",
    "estonian": "et",
    "faroese": "fo",
    "filipino": "tl",
    "galician": "gl",
    "georgian": "ka",
    "gujarati": "gu",
    "haitian creole": "ht",
    "hausa": "ha",
    "hawaiian": "haw",
    "hebrew": "he",
    "icelandic": "is",
    "javanese": "jw",
    "kannada": "kn",
    "kazakh": "kk",
    "khmer": "km",
    "lao": "lo",
    "latin": "la",
    "latvian": "lv",
    "lingala": "ln",
    "lithuanian": "lt",
    "luxembourgish": "lb",
    "malagasy": "mg",
    "malayalam": "ml",
    "maltese": "mt",
    "maori": "mi",
    "marathi": "mr",
    "mongolian": "mn",
    "myanmar": "my",
    "nepali": "ne",
    "norwegian": "no",
    "nynorsk": "nn",
    "occitan": "oc",
    "pashto": "ps",
    "punjabi": "pa",
    "sanskrit": "sa",
    "serbian": "sr",
    "shona": "sn",
    "sindhi": "sd",
    "sinhala": "si",
    "slovak": "sk",
    "slovenian": "sl",
    "somali": "so",
    "sundanese": "su",
    "swahili": "sw",
    "tagalog": "tl",
    "tajik": "tg",
    "tamil": "ta",
    "tatar": "tt",
    "telugu": "te",
    "tibetan": "bo",
    "turkmen": "tk",
    "ukrainian": "uk",
    "urdu": "ur",
    "uzbek": "uz",
    "welsh": "cy",
    "yiddish": "yi",
    "yoruba": "yo",
}

# Measured peak process physical footprint / accelerator memory in MiB for each
# supported model (including 1..20 s partial sweeps with bounded MLX cache).
# Used by select_engine and probe_engines against the host memory budget
# (default: 25% of physical RAM).
MODEL_MEMORY_MB: dict[str, int] = {
    "mlx-community/Qwen3-ASR-1.7B-8bit": 3628,
    "mlx-community/Qwen3-ASR-0.6B-8bit": 2160,
    "large-v3": 3100,
    "large-v2": 3100,
    "large-v1": 3100,
    "large": 3100,
    "large-v3-turbo": 1800,
    "turbo": 1800,
    "medium": 1800,
    "medium.en": 1800,
    "small": 950,
    "small.en": 950,
    "base": 460,
    "base.en": 460,
    "tiny": 280,
    "tiny.en": 280,
    # Compact sherpa-onnx INT8 models (conservative upper bounds <= 800 MiB;
    # isolated single-process Linux x86_64 VmHWM measured 303-413 MiB,
    # hotword-enabled Zipformer slightly higher).
    "csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20": 550,
    "sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20": 550,
    "csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17": 600,
    "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17": 600,
    "csukuangfj/sherpa-onnx-streaming-paraformer-bilingual-zh-en": 550,
    "sherpa-onnx-streaming-paraformer-bilingual-zh-en": 550,
    "pocketsphinx": 160,
}

QWEN_MODELS: tuple[str, ...] = (
    "mlx-community/Qwen3-ASR-1.7B-8bit",
    "mlx-community/Qwen3-ASR-0.6B-8bit",
)

WHISPER_REPOS: dict[str, str] = {
    "large-v3": "Systran/faster-whisper-large-v3",
    "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
    "turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
    "medium": "Systran/faster-whisper-medium",
    "medium.en": "Systran/faster-whisper-medium.en",
    "small": "Systran/faster-whisper-small",
    "small.en": "Systran/faster-whisper-small.en",
    "base": "Systran/faster-whisper-base",
    "base.en": "Systran/faster-whisper-base.en",
    "tiny": "Systran/faster-whisper-tiny",
    "tiny.en": "Systran/faster-whisper-tiny.en",
}

WHISPER_MULTILINGUAL_ORDER: tuple[str, ...] = (
    "large-v3",
    "large-v3-turbo",
    "medium",
    "small",
    "base",
    "tiny",
)

WHISPER_ENGLISH_ORDER: tuple[str, ...] = (
    "medium.en",
    "small.en",
    "base.en",
    "tiny.en",
)

INSTALL_WHISPER = 'pip install "open-local-voice-runtime[whisper] @ git+https://github.com/phil8-li/open-local-voice-runtime"'
INSTALL_POCKETSPHINX = 'pip install "pocketsphinx>=5.0.4,<6"'
DOWNLOAD_QWEN_SMALL = "hf download mlx-community/Qwen3-ASR-0.6B-8bit"
DOWNLOAD_WHISPER_SMALL = "hf download Systran/faster-whisper-small"


@dataclass(frozen=True)
class EngineStatus:
    name: str
    available: bool
    info: EngineInfo | None
    model: str | None
    memory_mb: int | None
    reason: str
    install: str


class SegmentEngine:
    """Adapt any existing SegmentRecognizer to the live Engine protocol.

    Always passes ``initial_prompt=""`` so text feedback cannot repeat errors
    across utterances.
    """

    def __init__(self, recognizer: SegmentRecognizer, info: EngineInfo) -> None:
        self._recognizer = recognizer
        self.info = info

    def run(self, request: RecognitionRequest) -> Recognition:
        if len(request.pcm) % 2 != 0:
            raise EngineError("invalid-audio", "odd-pcm-bytes")
        if not request.pcm or request.cancelled():
            return Recognition(text="", words=(), language=request.language)
        words = tuple(self._recognizer.recognize(request.pcm, initial_prompt=""))
        text = "".join(word.text for word in words).strip()
        language = request.language
        if language is None and self.info.languages and len(self.info.languages) == 1:
            language = self.info.languages[0]
        return Recognition(text=text, words=words, language=language)

    def close(self) -> None:
        closer = getattr(self._recognizer, "close", None)
        if callable(closer):
            closer()


class _FasterWhisperEngine:
    """Offline faster-whisper CPU INT8 engine with hotwords.

    Cancellation is checked before transcription, after setup/language
    detection, and between decoded segments; a single CTranslate2 decode
    window (up to 30 s) runs to completion and cannot be interrupted inside
    one process. Use EngineHost(..., isolation="process") for mid-window
    interruption.
    """

    def __init__(
        self,
        model: str | Path,
        *,
        language: str | None = None,
        cpu_threads: int = 4,
    ) -> None:
        try:
            import numpy as np
            from faster_whisper import WhisperModel
        except ImportError:
            raise EngineError(
                "engine-unavailable",
                "faster-whisper-missing",
                hint=INSTALL_WHISPER,
            ) from None

        lang_code = _whisper_language_code(language)
        if lang_code is not None and lang_code not in WHISPER_LANGUAGES:
            raise EngineError(
                "engine-unavailable",
                f"language {lang_code} not supported",
            )

        snapshot = _resolve_whisper_snapshot(str(model))
        if snapshot is None:
            repo = WHISPER_REPOS.get(str(model), str(model))
            hint = _download_hint(repo, fallback=DOWNLOAD_WHISPER_SMALL)
            raise EngineError(
                "engine-unavailable",
                "model-not-cached",
                hint=hint,
            )
        if not (snapshot / "tokenizer.json").is_file():
            repo = WHISPER_REPOS.get(str(model), str(model))
            raise EngineError(
                "engine-unavailable",
                "tokenizer-missing",
                hint=_download_hint(repo, fallback=DOWNLOAD_WHISPER_SMALL),
            )

        self._np = np
        self._language = lang_code
        self._model = WhisperModel(
            str(snapshot),
            device="cpu",
            compute_type="int8",
            cpu_threads=cpu_threads,
            local_files_only=True,
        )
        self._timestamp_begin: int | None = None
        try:
            from faster_whisper.tokenizer import Tokenizer

            tok = Tokenizer(
                self._model.hf_tokenizer,
                self._model.model.is_multilingual,
                task="transcribe",
                language=lang_code or "en",
            )
            self._timestamp_begin = int(tok.timestamp_begin)
        except Exception:
            self._timestamp_begin = None

        label = Path(model).name if Path(model).is_dir() else str(model)
        en_only = label.endswith(".en")
        if en_only and lang_code is not None and lang_code != "en":
            raise EngineError(
                "engine-unavailable",
                "english-only-model",
                hint=DOWNLOAD_WHISPER_SMALL,
            )
        self.info = EngineInfo(
            name=f"faster-whisper:{label}",
            word_times=True,
            phrases=True,
            languages=("en",) if en_only else WHISPER_LANGUAGES,
            max_seconds=MAX_UTTERANCE_SECONDS,
            alternatives=True,
        )

    def _max_new_tokens(self, n_samples: int, hotwords: str | None) -> int:
        model_max_length = int(getattr(self._model, "max_length", 448) or 448)
        half_limit = max(1, model_max_length // 2 - 1)
        # sot_sequence is 1 token (.en) or 3 tokens (multilingual); reserve 4.
        prompt_len = 4
        if hotwords:
            hf_tok = getattr(self._model, "hf_tokenizer", None)
            if hf_tok is not None and callable(getattr(hf_tok, "encode", None)):
                encoded = hf_tok.encode(" " + hotwords.strip())
                tok_ids = encoded.ids if hasattr(encoded, "ids") else encoded
                hw_len = min(half_limit, len(tok_ids))
            else:
                hw_len = half_limit
            prompt_len += 1 + hw_len  # sot_prev + hotword tokens
        max_allowed = max(1, model_max_length - prompt_len)
        desired = max(32, int(32 + 14 * (n_samples / SAMPLE_RATE)))
        return min(max_allowed, desired)

    def run(self, request: RecognitionRequest) -> Recognition:
        if self._model is None:
            raise EngineError("engine-failed", "engine-closed")
        if len(request.pcm) % 2 != 0:
            raise EngineError("invalid-audio", "odd-pcm-bytes")
        hotwords = validate_phrases(request.phrases)
        if not request.pcm or request.cancelled():
            return Recognition(text="", words=(), language=request.language)

        samples = (
            self._np.frombuffer(request.pcm, dtype="<i2").astype(self._np.float32)
            / 32768.0
        )
        lang_arg = _whisper_language_code(request.language) or self._language
        if lang_arg is not None and lang_arg not in WHISPER_LANGUAGES:
            raise EngineError(
                "engine-unavailable",
                f"language {lang_arg} not supported",
            )
        max_tokens = self._max_new_tokens(len(samples), hotwords)
        segments, seg_info = self._model.transcribe(
            samples,
            language=lang_arg,
            initial_prompt=None,
            hotwords=hotwords,
            vad_filter=False,
            no_speech_threshold=0.6,
            word_timestamps=True,
            condition_on_previous_text=False,
            beam_size=1,
            temperature=0.0,
            max_new_tokens=max_tokens,
        )
        if request.cancelled():
            return Recognition(text="", words=(), language=None)

        words: list[TimedWord] = []
        parts: list[str] = []
        n_samples = len(samples)
        for segment in segments:
            if request.cancelled():
                return Recognition(text="", words=(), language=None)
            seg_tokens = getattr(segment, "tokens", None) or ()
            if len(seg_tokens) >= max_tokens or (
                self._timestamp_begin is not None
                and len(seg_tokens) >= 2
                and seg_tokens[0] >= self._timestamp_begin
                and seg_tokens[-1] < self._timestamp_begin
            ):
                raise EngineError("engine-failed", "output-limit")
            seg_words = getattr(segment, "words", None) or ()
            if seg_words:
                for word in seg_words:
                    start = max(0, min(n_samples - 1, round(word.start * SAMPLE_RATE)))
                    end = min(n_samples, max(start + 1, round(word.end * SAMPLE_RATE)))
                    words.append(TimedWord(start, end, word.word))
                    parts.append(word.word)
            elif getattr(segment, "text", ""):
                parts.append(segment.text)

        detected = getattr(seg_info, "language", None) or lang_arg
        text = "".join(parts).strip()
        alts: tuple[str, ...] = ()
        want_alts = int(getattr(request, "alternatives", 0) or 0)
        if request.final and want_alts > 0 and text and not request.cancelled():
            alts = self._extract_alternatives(
                samples,
                language=detected,
                hotwords=hotwords,
                primary_text=text,
                count=min(8, want_alts),
                max_tokens=max_tokens,
                cancelled=request.cancelled,
            )
        return Recognition(
            text=text, words=tuple(words), language=detected, alternatives=alts
        )

    def _extract_alternatives(
        self,
        samples: Any,
        *,
        language: str | None,
        hotwords: str | None,
        primary_text: str,
        count: int,
        max_tokens: int,
        cancelled: Any = None,
    ) -> tuple[str, ...]:
        """Decode N-best alternative readings via CTranslate2 beam search when opted in."""
        fe = getattr(self._model, "feature_extractor", None)
        encode_fn = getattr(self._model, "encode", None)
        get_prompt = getattr(self._model, "get_prompt", None)
        inner_model = getattr(self._model, "model", None)
        if fe is None or not callable(encode_fn) or not callable(get_prompt) or inner_model is None:
            return ()
        is_cancelled = cancelled if callable(cancelled) else (lambda: False)
        try:
            if is_cancelled():
                return ()
            from faster_whisper.tokenizer import Tokenizer

            features = fe(samples)
            nb_max = int(getattr(fe, "nb_max_frames", 3000) or 3000)
            if features.shape[-1] < nb_max:
                features = self._np.pad(features, ((0, 0), (0, nb_max - features.shape[-1])))
            else:
                features = features[:, :nb_max]
            if is_cancelled():
                return ()
            encoder_output = encode_fn(features)
            if is_cancelled():
                return ()
            tok = Tokenizer(
                self._model.hf_tokenizer,
                bool(getattr(inner_model, "is_multilingual", True)),
                task="transcribe",
                language=language or "en",
            )
            prompt = get_prompt(
                tok,
                [],
                without_timestamps=True,
                prefix=None,
                hotwords=hotwords,
            )
            beam = max(2, min(9, count + 1))
            max_len = min(int(getattr(self._model, "max_length", 448) or 448), len(prompt) + max_tokens)
            if is_cancelled():
                return ()
            gen_results = inner_model.generate(
                encoder_output,
                [prompt],
                beam_size=beam,
                num_hypotheses=beam,
                max_length=max_len,
                return_scores=False,
            )
            if is_cancelled() or not gen_results:
                return ()
            ts_begin = int(tok.timestamp_begin)
            seen = {primary_text}
            out: list[str] = []
            for seq in gen_results[0].sequences_ids:
                if is_cancelled():
                    return ()
                cand = tok.decode([t for t in seq if t < ts_begin]).strip()
                if not cand or cand in seen:
                    continue
                try:
                    encoded = cand.encode("utf-8")
                except UnicodeEncodeError:
                    continue
                if len(encoded) > VOICE_STREAM_MAX_TEXT_BYTES:
                    continue
                seen.add(cand)
                out.append(cand)
                if len(out) >= count:
                    break
            return tuple(out)
        except Exception:
            return ()

    def close(self) -> None:
        self._model = None


def _is_apple_silicon() -> bool:
    return sys.platform == "darwin" and platform.machine().lower() in (
        "arm64",
        "aarch64",
    )


def _has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def _physical_memory_mb() -> int:
    try:
        if hasattr(os, "sysconf"):
            pages = os.sysconf("SC_PHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            if (
                isinstance(pages, int)
                and isinstance(page_size, int)
                and pages > 0
                and page_size > 0
            ):
                return (pages * page_size) // (1024 * 1024)
    except (OSError, ValueError):
        pass
    if sys.platform == "win32":
        try:
            import ctypes

            class _MemStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MemStatus()
            stat.dwLength = ctypes.sizeof(stat)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
                return int(stat.ullTotalPhys // (1024 * 1024))
        except Exception:
            pass
    return 8192


def _default_memory_budget_mb() -> int:
    return max(128, _physical_memory_mb() // 4)


def _expand_path(raw: str) -> Path:
    return Path(os.path.expanduser(os.path.expandvars(raw)))


def _hf_cache_dir() -> Path:
    explicit = os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE")
    if explicit:
        return _expand_path(explicit)
    hf_home = os.environ.get("HF_HOME")
    if hf_home:
        return _expand_path(hf_home) / "hub"
    xdg_cache = os.environ.get("XDG_CACHE_HOME")
    if xdg_cache:
        return _expand_path(xdg_cache) / "huggingface" / "hub"
    return Path(os.path.expanduser("~")) / ".cache" / "huggingface" / "hub"


def _snapshot_complete(snapshot: Path, required_files: tuple[str, ...]) -> bool:
    if not snapshot.is_dir():
        return False
    for pattern in required_files:
        if "*" in pattern:
            if not any(p.is_file() for p in snapshot.glob(pattern)):
                return False
        elif not (snapshot / pattern).is_file():
            return False
    return True


def _find_cached_hf_snapshot(
    repo_id: str, required_files: tuple[str, ...]
) -> Path | None:
    if "/" not in repo_id:
        return None
    repo_dir = _hf_cache_dir() / ("models--" + repo_id.replace("/", "--"))
    snapshots_dir = repo_dir / "snapshots"
    if not snapshots_dir.is_dir():
        return None
    ref_main = repo_dir / "refs" / "main"
    if ref_main.is_file():
        try:
            rev = ref_main.read_text(encoding="utf-8").strip()
        except OSError:
            rev = ""
        if rev:
            candidate = snapshots_dir / rev
            if _snapshot_complete(candidate, required_files):
                return candidate
    for candidate in sorted(snapshots_dir.iterdir(), reverse=True):
        if _snapshot_complete(candidate, required_files):
            return candidate
    return None


def _resolve_qwen_snapshot(model: str) -> Path | None:
    path = Path(model)
    if path.is_dir() and _snapshot_complete(path, ("config.json", "*.safetensors")):
        return path
    return _find_cached_hf_snapshot(model, ("config.json", "*.safetensors"))


def _resolve_whisper_snapshot(model: str) -> Path | None:
    path = Path(model)
    if path.is_dir() and _snapshot_complete(path, ("model.bin", "tokenizer.json")):
        return path
    repo_id = WHISPER_REPOS.get(model, model)
    return _find_cached_hf_snapshot(repo_id, ("model.bin", "tokenizer.json"))


def _is_english(language: str | None) -> bool:
    if language is None:
        return True
    cleaned = language.strip().lower().replace("_", "-")
    return (
        cleaned == ""
        or cleaned == "en"
        or cleaned.startswith("en-")
        or cleaned == "english"
    )


def _whisper_language_code(language: str | None) -> str | None:
    if language is None or not language.strip():
        return None
    cleaned = language.strip().lower().replace("_", "-")
    if cleaned in _WHISPER_NAME_TO_ISO:
        return _WHISPER_NAME_TO_ISO[cleaned]
    parts = cleaned.split("-", 2)
    if parts[:2] == ["zh", "yue"]:
        return "yue"
    return parts[0]


def language_codes(language: str | None) -> set[str]:
    """Every code that a spelling can mean: `en_US`, `EN` or `English`. A session uses it to accept what select_engine
    accepted. Empty: the engine detects the language."""
    if language is None or not language.strip():
        return set()
    full = language.strip().lower().replace("_", "-")
    codes = {full, full.split("-")[0], _normalize_iso(language), _whisper_language_code(language)}
    return {code for code in codes if code}


def _budget_download_hint(
    candidates: tuple[str, ...],
    budget_mb: int,
    *,
    is_cached: Any,
    repo_of: Any,
    default_mem: int,
    fallback: str,
) -> str:
    """Choose the largest uncached candidate that fits budget_mb, else name needed RAM."""
    for cand in candidates:
        mem = _model_memory_mb(cand, default_mem)
        if mem <= budget_mb and not is_cached(cand):
            return _download_hint(repo_of(cand), fallback=fallback)
    min_needed = min(_model_memory_mb(c, default_mem) for c in candidates)
    return f"increase memory_mb to at least {min_needed}"


def _download_hint(target: str, *, fallback: str) -> str:
    """Return an offline-safe download command without echoing local filesystem paths."""
    if (
        not target
        or target.startswith(("/", ".", "~"))
        or "\\" in target
        or ":" in target
    ):
        return fallback
    return f"hf download {target}"


def _model_memory_mb(model: str, default: int) -> int:
    if model in MODEL_MEMORY_MB:
        return MODEL_MEMORY_MB[model]
    for size, repo in WHISPER_REPOS.items():
        if model == repo:
            return MODEL_MEMORY_MB.get(size, default)
    for short, repo in SHERPA_REPOS.items():
        if model == repo or model == short:
            return MODEL_MEMORY_MB.get(repo, MODEL_MEMORY_MB.get(short, default))
    # Also match a local directory whose basename matches a known sherpa model.
    base_name = Path(model).name
    if base_name in MODEL_MEMORY_MB:
        return MODEL_MEMORY_MB[base_name]
    return default


def _probe_qwen(
    budget_mb: int,
    model: str | None = None,
    *,
    language: str | None = None,
) -> EngineStatus:
    if not _is_apple_silicon():
        return EngineStatus(
            name="qwen-mlx",
            available=False,
            info=None,
            model=None,
            memory_mb=None,
            reason="requires Apple Silicon (macOS arm64)",
            install=INSTALL_WHISPER,
        )
    if not _has_module("mlx_audio"):
        return EngineStatus(
            name="qwen-mlx",
            available=False,
            info=None,
            model=None,
            memory_mb=None,
            reason="mlx-audio not installed",
            install=INSTALL_MLX,
        )
    codes = language_codes(language)  # The rule of a session, so that both give one answer.
    if codes and not codes & set(QWEN_LANGUAGES):
        return EngineStatus(
            name="qwen-mlx",
            available=False,
            info=None,
            model=None,
            memory_mb=None,
            reason=f"language {_whisper_language_code(language)} not supported",
            install=INSTALL_WHISPER,
        )

    candidates = (model,) if model is not None else QWEN_MODELS
    cached_too_large: tuple[str, int] | None = None
    default_qwen_mem = MODEL_MEMORY_MB[QWEN_MODELS[-1]]
    for candidate in candidates:
        if _resolve_qwen_snapshot(candidate) is None:
            continue
        mem = _model_memory_mb(candidate, default_qwen_mem)
        if mem <= budget_mb:
            info = EngineInfo(
                name=f"qwen-mlx:{candidate}",
                word_times=False,
                phrases=True,
                languages=QWEN_LANGUAGES,
                max_seconds=MAX_UTTERANCE_SECONDS,
            )
            return EngineStatus(
                name="qwen-mlx",
                available=True,
                info=info,
                model=candidate,
                memory_mb=mem,
                reason="cached locally",
                install="",
            )
        if cached_too_large is None or mem < cached_too_large[1]:
            cached_too_large = (candidate, mem)

    if cached_too_large is not None:
        cand_name, cand_mem = cached_too_large
        hint = _budget_download_hint(
            candidates,
            budget_mb,
            is_cached=lambda c: _resolve_qwen_snapshot(c) is not None,
            repo_of=lambda c: c,
            default_mem=default_qwen_mem,
            fallback=DOWNLOAD_QWEN_SMALL,
        )
        return EngineStatus(
            name="qwen-mlx",
            available=False,
            info=None,
            model=cand_name,
            memory_mb=cand_mem,
            reason=f"cached model needs {cand_mem} MB (budget {budget_mb} MB)",
            install=hint,
        )

    if model is not None:
        mem_req = _model_memory_mb(model, default_qwen_mem)
        hint = (
            _download_hint(model, fallback=DOWNLOAD_QWEN_SMALL)
            if mem_req <= budget_mb
            else f"increase memory_mb to at least {mem_req}"
        )
    else:
        hint = _budget_download_hint(
            QWEN_MODELS,
            budget_mb,
            is_cached=lambda c: _resolve_qwen_snapshot(c) is not None,
            repo_of=lambda c: c,
            default_mem=default_qwen_mem,
            fallback=DOWNLOAD_QWEN_SMALL,
        )
    return EngineStatus(
        name="qwen-mlx",
        available=False,
        info=None,
        model=None,
        memory_mb=None,
        reason="no cached Qwen3-ASR model",
        install=hint,
    )


def _probe_whisper(
    budget_mb: int,
    *,
    model: str | None = None,
    language: str | None = None,
) -> EngineStatus:
    if not _has_module("faster_whisper"):
        return EngineStatus(
            name="faster-whisper",
            available=False,
            info=None,
            model=None,
            memory_mb=None,
            reason="faster-whisper not installed",
            install=INSTALL_WHISPER,
        )

    lang_code = _whisper_language_code(language)
    if lang_code is not None and lang_code not in WHISPER_LANGUAGES:
        return EngineStatus(
            name="faster-whisper",
            available=False,
            info=None,
            model=None,
            memory_mb=None,
            reason=f"language {lang_code} not supported",
            install="",
        )

    if model is not None and model.endswith(".en") and not _is_english(language):
        return EngineStatus(
            name="faster-whisper",
            available=False,
            info=None,
            model=None,
            memory_mb=None,
            reason="english-only-model",
            install=DOWNLOAD_WHISPER_SMALL,
        )

    if model is not None:
        candidates: tuple[str, ...] = (model,)
    elif language is not None and _is_english(language):
        candidates = WHISPER_MULTILINGUAL_ORDER + WHISPER_ENGLISH_ORDER
    else:
        candidates = WHISPER_MULTILINGUAL_ORDER

    cached_too_large: tuple[str, int] | None = None
    for candidate in candidates:
        if (
            candidate.endswith(".en")
            and not (language is not None and _is_english(language))
            and model is None
        ):
            continue
        if _resolve_whisper_snapshot(candidate) is None:
            continue
        mem = _model_memory_mb(candidate, 950)
        if mem <= budget_mb:
            en_only = candidate.endswith(".en")
            info = EngineInfo(
                name=f"faster-whisper:{candidate}",
                word_times=True,
                phrases=True,
                languages=("en",) if en_only else WHISPER_LANGUAGES,
                max_seconds=MAX_UTTERANCE_SECONDS,
                alternatives=True,
            )
            return EngineStatus(
                name="faster-whisper",
                available=True,
                info=info,
                model=candidate,
                memory_mb=mem,
                reason="cached locally",
                install="",
            )
        if cached_too_large is None or mem < cached_too_large[1]:
            cached_too_large = (candidate, mem)

    if cached_too_large is not None:
        cand_name, cand_mem = cached_too_large
        hint = _budget_download_hint(
            candidates,
            budget_mb,
            is_cached=lambda c: _resolve_whisper_snapshot(c) is not None,
            repo_of=lambda c: WHISPER_REPOS.get(c, c),
            default_mem=950,
            fallback=DOWNLOAD_WHISPER_SMALL,
        )
        return EngineStatus(
            name="faster-whisper",
            available=False,
            info=None,
            model=cand_name,
            memory_mb=cand_mem,
            reason=f"cached model needs {cand_mem} MB (budget {budget_mb} MB)",
            install=hint,
        )

    if model is not None:
        mem_req = _model_memory_mb(model, 950)
        target_repo = WHISPER_REPOS.get(model, model)
        hint = (
            _download_hint(target_repo, fallback=DOWNLOAD_WHISPER_SMALL)
            if mem_req <= budget_mb
            else f"increase memory_mb to at least {mem_req}"
        )
    else:
        hint = _budget_download_hint(
            candidates,
            budget_mb,
            is_cached=lambda c: _resolve_whisper_snapshot(c) is not None,
            repo_of=lambda c: WHISPER_REPOS.get(c, c),
            default_mem=950,
            fallback=DOWNLOAD_WHISPER_SMALL,
        )
    return EngineStatus(
        name="faster-whisper",
        available=False,
        info=None,
        model=None,
        memory_mb=None,
        reason="no cached multilingual faster-whisper model",
        install=hint,
    )


def _probe_sherpa(
    budget_mb: int,
    *,
    model: str | None = None,
    language: str | None = None,
    phrases: bool = False,
) -> EngineStatus:
    if not _has_module("sherpa_onnx"):
        return EngineStatus(
            name="sherpa-onnx",
            available=False,
            info=None,
            model=None,
            memory_mb=None,
            reason="sherpa-onnx not installed",
            install=INSTALL_SHERPA,
        )
    if not _has_module("numpy"):
        return EngineStatus(
            name="sherpa-onnx",
            available=False,
            info=None,
            model=None,
            memory_mb=None,
            reason="numpy not installed",
            install=INSTALL_NUMPY,
        )

    codes = language_codes(language)
    candidates = (model,) if model is not None else SHERPA_MODELS
    cached_too_large: tuple[str, int] | None = None
    last_mismatch_reason: str | None = None
    default_mem = 600

    for candidate in candidates:
        snap = _resolve_sherpa_snapshot(candidate)
        if snap is None:
            continue
        meta = inspect_sherpa_model_dir(snap)
        if meta is None:
            continue
        supported_langs: tuple[str, ...] = meta["languages"]
        if codes and not (codes & set(supported_langs)):
            last_mismatch_reason = "language-not-supported"
            continue
        if phrases and not meta["phrases"]:
            last_mismatch_reason = "phrases not supported by cached sherpa-onnx model"
            continue
        mem = _model_memory_mb(candidate, default_mem)
        if mem <= budget_mb:
            label = candidate if (candidate in SHERPA_MODELS or candidate in SHERPA_REPOS) else meta["kind"]
            info = _make_engine_info(
                name=f"sherpa-onnx:{label}",
                word_times=meta["kind"] in ("streaming-transducer", "sense-voice"),
                phrases=bool(meta["phrases"]),
                languages=supported_langs,
                max_seconds=MAX_UTTERANCE_SECONDS,
                streaming=bool(meta["streaming"]),
                streaming_final=bool(meta["streaming_final"]),
            )
            return EngineStatus(
                name="sherpa-onnx",
                available=True,
                info=info,
                model=candidate,
                memory_mb=mem,
                reason="cached locally",
                install="",
            )
        if cached_too_large is None or mem < cached_too_large[1]:
            cached_too_large = (candidate, mem)

    if cached_too_large is not None:
        cand_name, cand_mem = cached_too_large
        hint = _budget_download_hint(
            candidates,
            budget_mb,
            is_cached=lambda c: _resolve_sherpa_snapshot(c) is not None,
            repo_of=lambda c: SHERPA_REPOS.get(c, c),
            default_mem=default_mem,
            fallback=DOWNLOAD_SHERPA_DEFAULT,
        )
        return EngineStatus(
            name="sherpa-onnx",
            available=False,
            info=None,
            model=cand_name,
            memory_mb=cand_mem,
            reason=f"cached model needs {cand_mem} MB (budget {budget_mb} MB)",
            install=hint,
        )

    if last_mismatch_reason is not None:
        return EngineStatus(
            name="sherpa-onnx",
            available=False,
            info=None,
            model=None,
            memory_mb=None,
            reason=last_mismatch_reason,
            install=DOWNLOAD_SHERPA_DEFAULT,
        )

    if model is not None:
        mem_req = _model_memory_mb(model, default_mem)
        known_repo = SHERPA_REPOS.get(model)
        if known_repo is None and model in SHERPA_MODELS:
            known_repo = model
        hint = (
            (f"hf download {known_repo}" if known_repo else DOWNLOAD_SHERPA_DEFAULT)
            if mem_req <= budget_mb
            else f"increase memory_mb to at least {mem_req}"
        )
    else:
        hint = _budget_download_hint(
            candidates,
            budget_mb,
            is_cached=lambda c: _resolve_sherpa_snapshot(c) is not None,
            repo_of=lambda c: SHERPA_REPOS.get(c, c),
            default_mem=default_mem,
            fallback=DOWNLOAD_SHERPA_DEFAULT,
        )
    return EngineStatus(
        name="sherpa-onnx",
        available=False,
        info=None,
        model=None,
        memory_mb=None,
        reason="no cached sherpa-onnx model",
        install=hint,
    )


def _probe_pocketsphinx(
    budget_mb: int,
    *,
    language: str | None = None,
    phrases: bool = False,
) -> EngineStatus:
    if not _has_module("pocketsphinx"):
        return EngineStatus(
            name="pocketsphinx",
            available=False,
            info=None,
            model=None,
            memory_mb=None,
            reason="pocketsphinx not installed",
            install=INSTALL_POCKETSPHINX,
        )
    if not _is_english(language):
        return EngineStatus(
            name="pocketsphinx",
            available=False,
            info=None,
            model="pocketsphinx-en-us",
            memory_mb=MODEL_MEMORY_MB["pocketsphinx"],
            reason="English only",
            install=INSTALL_WHISPER,
        )
    if phrases:
        return EngineStatus(
            name="pocketsphinx",
            available=False,
            info=None,
            model="pocketsphinx-en-us",
            memory_mb=MODEL_MEMORY_MB["pocketsphinx"],
            reason="phrases not supported",
            install=INSTALL_WHISPER,
        )
    mem = MODEL_MEMORY_MB["pocketsphinx"]
    if mem > budget_mb:
        return EngineStatus(
            name="pocketsphinx",
            available=False,
            info=None,
            model="pocketsphinx-en-us",
            memory_mb=mem,
            reason=f"needs {mem} MB (budget {budget_mb} MB)",
            install=f"increase memory_mb to at least {mem}",
        )
    info = EngineInfo(
        name="pocketsphinx",
        word_times=True,
        phrases=False,
        languages=("en",),
        max_seconds=MAX_UTTERANCE_SECONDS,
    )
    return EngineStatus(
        name="pocketsphinx",
        available=True,
        info=info,
        model="pocketsphinx-en-us",
        memory_mb=mem,
        reason="installed",
        install="",
    )


def _build_qwen_mlx(model: str) -> Engine:
    return QwenMlxEngine(model)


def _build_faster_whisper(model: str, language: str | None = None) -> Engine:
    return _FasterWhisperEngine(model, language=language)


def _build_sherpa(
    model: str, language: str | None = None, phrases: bool = False
) -> Engine:
    return SherpaOnnxEngine(model, language=language, use_hotwords=phrases)


def _build_pocketsphinx() -> Engine:
    from local_voice import PocketSphinxRecognizer

    info = EngineInfo(
        name="pocketsphinx",
        word_times=True,
        phrases=False,
        languages=("en",),
        max_seconds=MAX_UTTERANCE_SECONDS,
    )
    return SegmentEngine(PocketSphinxRecognizer(), info)


def probe_engines(*, include_optional: bool = False) -> tuple[EngineStatus, ...]:
    """Probe local engines without loading models or using the network.

    Pass ``include_optional=True`` to also include optional backends such as
    ``sherpa-onnx``.
    """
    budget = _default_memory_budget_mb()
    if include_optional:
        return (
            _probe_qwen(budget),
            _probe_whisper(budget),
            _probe_sherpa(budget),
            _probe_pocketsphinx(budget),
        )
    return (
        _probe_qwen(budget),
        _probe_whisper(budget),
        _probe_pocketsphinx(budget),
    )


def select_engine(
    name: str = "auto",
    *,
    model: str | None = None,
    language: str | None = None,
    phrases: bool = False,
    memory_mb: int | None = None,
) -> EngineFactory:
    """Return a picklable EngineFactory for the chosen local engine.

    Never downloads models. Raises EngineError('engine-unavailable', ..., hint=...)
    when no matching engine is installed and cached within the memory budget.
    """
    if name not in ("auto", "qwen-mlx", "faster-whisper", "sherpa-onnx", "pocketsphinx"):
        raise ValueError(
            "Expected engine name to be auto, qwen-mlx, faster-whisper, sherpa-onnx, or pocketsphinx"
        )
    if memory_mb is not None and (type(memory_mb) is not int or memory_mb <= 0):
        raise ValueError("Expected memory_mb to be a positive integer")

    budget = memory_mb if memory_mb is not None else _default_memory_budget_mb()

    if name == "qwen-mlx":
        status = _probe_qwen(budget, model=model, language=language)
        if not status.available or status.model is None:
            raise EngineError("engine-unavailable", status.reason, hint=status.install)
        return partial(_build_qwen_mlx, status.model)

    if name == "faster-whisper":
        if model is not None and model.endswith(".en") and not _is_english(language):
            raise EngineError(
                "engine-unavailable",
                "english-only-model",
                hint=DOWNLOAD_WHISPER_SMALL,
            )
        status = _probe_whisper(budget, model=model, language=language)
        if not status.available or status.model is None:
            raise EngineError("engine-unavailable", status.reason, hint=status.install)
        return partial(_build_faster_whisper, status.model, language=language)

    if name == "sherpa-onnx":
        status = _probe_sherpa(budget, model=model, language=language, phrases=phrases)
        if not status.available or status.model is None:
            raise EngineError("engine-unavailable", status.reason, hint=status.install)
        return partial(_build_sherpa, status.model, language=language, phrases=phrases)

    if name == "pocketsphinx":
        status = _probe_pocketsphinx(budget, language=language, phrases=phrases)
        if not status.available:
            raise EngineError("engine-unavailable", status.reason, hint=status.install)
        return partial(_build_pocketsphinx)

    # name == "auto": qwen-mlx -> faster-whisper -> sherpa-onnx -> pocketsphinx
    qwen = _probe_qwen(budget, model=model, language=language)
    if qwen.available and qwen.model is not None:
        return partial(_build_qwen_mlx, qwen.model)

    whisper = _probe_whisper(budget, model=model, language=language)
    if whisper.available and whisper.model is not None:
        return partial(_build_faster_whisper, whisper.model, language=language)

    sherpa = _probe_sherpa(budget, model=model, language=language, phrases=phrases)
    if sherpa.available and sherpa.model is not None:
        return partial(_build_sherpa, sherpa.model, language=language, phrases=phrases)

    ps = _probe_pocketsphinx(budget, language=language, phrases=phrases)
    if ps.available and model is None:
        return partial(_build_pocketsphinx)

    # Pick the most actionable install/download hint for this host.
    if (
        _is_apple_silicon()
        and budget >= MODEL_MEMORY_MB["mlx-community/Qwen3-ASR-0.6B-8bit"]
    ):
        hint = qwen.install or DOWNLOAD_QWEN_SMALL
    elif budget >= MODEL_MEMORY_MB["tiny"]:
        hint = whisper.install or INSTALL_WHISPER
    elif (
        _is_english(language)
        and not phrases
        and budget >= MODEL_MEMORY_MB["pocketsphinx"]
    ):
        hint = ps.install or INSTALL_POCKETSPHINX
    else:
        hint = (
            f"increase memory_mb (budget {budget} MB) or install a smaller cached model"
        )

    raise EngineError(
        "engine-unavailable",
        f"no local engine fits (qwen-mlx: {qwen.reason}; faster-whisper: {whisper.reason}; sherpa-onnx: {sherpa.reason}; pocketsphinx: {ps.reason})",
        hint=hint,
    )


__all__ = [
    "EngineStatus",
    "MODEL_MEMORY_MB",
    "SHERPA_MODELS",
    "SegmentEngine",
    "probe_engines",
    "select_engine",
]
