"""Offline sherpa-onnx ASR engine adapter (clip and incremental streaming).

Supports compact ONNX INT8 models without network calls or auto-downloads:
- Streaming Zipformer transducer (zh-en bilingual, incremental + hotwords)
- Streaming Paraformer (zh-en bilingual, incremental)
- Offline SenseVoice-Small (zh, en, ja, ko, yue)
- Offline Paraformer (zh, en)

Imports ``sherpa_onnx`` and ``numpy`` inside functions only so importing this
module has zero third-party dependency cost.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from local_voice import TimedWord

from .contracts import (
    EngineError,
    EngineInfo,
    MAX_UTTERANCE_SECONDS,
    Recognition,
    RecognitionRequest,
    SAMPLE_RATE,
)
from .mlx_qwen import _NAME_TO_ISO, _normalize_iso, validate_phrases

INSTALL_SHERPA = 'pip install "sherpa-onnx>=1.10,<3" numpy'
INSTALL_NUMPY = 'pip install "numpy"'

SHERPA_BILINGUAL_LANGUAGES: tuple[str, ...] = ("zh", "en")
SHERPA_SENSEVOICE_LANGUAGES: tuple[str, ...] = ("zh", "en", "ja", "ko", "yue")

SHERPA_REPOS: dict[str, str] = {
    "sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20": (
        "csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20"
    ),
    "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17": (
        "csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
    ),
    "sherpa-onnx-streaming-paraformer-bilingual-zh-en": (
        "csukuangfj/sherpa-onnx-streaming-paraformer-bilingual-zh-en"
    ),
}

SHERPA_MODELS: tuple[str, ...] = (
    "csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20",
    "csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17",
    "csukuangfj/sherpa-onnx-streaming-paraformer-bilingual-zh-en",
)

DOWNLOAD_SHERPA_DEFAULT = (
    "hf download csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20"
)

_TAIL_PADDING_SECONDS = 0.4


def _make_engine_info(
    *,
    name: str,
    word_times: bool,
    phrases: bool,
    languages: tuple[str, ...],
    max_seconds: float = MAX_UTTERANCE_SECONDS,
    streaming: bool = False,
    streaming_final: bool = False,
) -> EngineInfo:
    kwargs: dict[str, Any] = {
        "name": name,
        "word_times": word_times,
        "phrases": phrases,
        "languages": languages,
        "max_seconds": max_seconds,
    }
    fields = getattr(EngineInfo, "__dataclass_fields__", {})
    if "streaming" in fields:
        kwargs["streaming"] = streaming
    if "streaming_final" in fields:
        kwargs["streaming_final"] = streaming_final
    return EngineInfo(**kwargs)


def _pick_onnx(folder: Path, prefix: str) -> Path | None:
    """Choose an ONNX file matching ``prefix`` preferring ``.int8.onnx``."""
    candidates = sorted(
        p for p in folder.iterdir() if p.is_file() and p.name.startswith(prefix) and p.name.endswith(".onnx")
    )
    if not candidates:
        return None
    int8 = [p for p in candidates if p.name.endswith(".int8.onnx")]
    return int8[0] if int8 else candidates[0]


def _is_sense_voice_tokens(tokens_path: Path) -> bool:
    try:
        with tokens_path.open("r", encoding="utf-8", errors="ignore") as fh:
            for _ in range(64):
                line = fh.readline()
                if not line:
                    break
                if "<|nospeech|>" in line or "<|zh|>" in line or "<|en|>" in line:
                    return True
    except OSError:
        return False
    return False


def inspect_sherpa_model_dir(folder: Path) -> dict[str, Any] | None:
    """Inspect a local sherpa-onnx model folder without loading weights.

    Returns a metadata dict with ``kind``, file paths, ``streaming``, ``phrases``,
    and ``languages``, or ``None`` if the directory is incomplete.
    """
    if not folder.is_dir():
        return None
    tokens = folder / "tokens.txt"
    if not tokens.is_file():
        return None

    encoder = _pick_onnx(folder, "encoder")
    decoder = _pick_onnx(folder, "decoder")
    joiner = _pick_onnx(folder, "joiner")
    if encoder is not None and decoder is not None and joiner is not None:
        bpe_vocab = folder / "bpe.vocab"
        return {
            "kind": "streaming-transducer",
            "tokens": tokens,
            "encoder": encoder,
            "decoder": decoder,
            "joiner": joiner,
            "bpe_vocab": bpe_vocab if bpe_vocab.is_file() else None,
            "streaming": True,
            "streaming_final": True,
            "phrases": True,
            "languages": SHERPA_BILINGUAL_LANGUAGES,
        }

    if encoder is not None and decoder is not None:
        return {
            "kind": "streaming-paraformer",
            "tokens": tokens,
            "encoder": encoder,
            "decoder": decoder,
            "streaming": True,
            "streaming_final": True,
            "phrases": False,
            "languages": SHERPA_BILINGUAL_LANGUAGES,
        }

    model_onnx = _pick_onnx(folder, "model")
    if model_onnx is not None:
        name_low = folder.name.lower()
        is_sv = "sense-voice" in name_low or "sense_voice" in name_low or _is_sense_voice_tokens(tokens)
        if is_sv:
            return {
                "kind": "sense-voice",
                "tokens": tokens,
                "model": model_onnx,
                "streaming": False,
                "streaming_final": False,
                "phrases": False,
                "languages": SHERPA_SENSEVOICE_LANGUAGES,
            }
        return {
            "kind": "offline-paraformer",
            "tokens": tokens,
            "model": model_onnx,
            "streaming": False,
            "streaming_final": False,
            "phrases": False,
            "languages": SHERPA_BILINGUAL_LANGUAGES,
        }

    return None


def _sherpa_language_code(language: str | None) -> str | None:
    if language is None or not language.strip():
        return None
    cleaned = language.strip().lower().replace("_", "-")
    if cleaned in ("auto", "none"):
        return None
    if cleaned in _NAME_TO_ISO:
        return _NAME_TO_ISO[cleaned]
    iso = _normalize_iso(language)
    if iso:
        return iso
    parts = cleaned.split("-", 2)
    if parts[:2] == ["zh", "yue"]:
        return "yue"
    return parts[0]


_HOTWORD_FORBIDDEN_CHARS = frozenset("#:@/\n\r\t")


def _load_hotword_vocab(
    tokens_path: Path, bpe_vocab_path: Path | None
) -> tuple[frozenset[str], frozenset[str]]:
    """Load (allowed_non_ascii_chars, allowed_ascii_letters) from tokens.txt (+ optional bpe.vocab).

    Only characters backed by the model's actual token table are passed to sherpa-onnx
    hotwords, preventing native C++ OOV warnings from printing phrase text to stderr.
    """
    tok_symbols: set[str] = set()
    try:
        for line in tokens_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            parts = line.strip().split()
            if not parts:
                continue
            sym = parts[0]
            if sym.startswith("<") or sym.startswith("#"):
                continue
            tok_symbols.add(sym)
    except OSError:
        return frozenset(), frozenset()

    allowed_non_ascii = frozenset(s for s in tok_symbols if len(s) == 1 and not s.isascii())
    tok_ascii_letters = {
        ch.upper()
        for s in tok_symbols
        for ch in s.lstrip("\u2581")
        if ch.isascii() and ch.isalpha()
    }
    if bpe_vocab_path is not None and bpe_vocab_path.is_file():
        bpe_ascii_letters: set[str] = set()
        try:
            for line in bpe_vocab_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                parts = line.strip().split()
                if not parts:
                    continue
                sym = parts[0]
                if sym.startswith("<") or sym.startswith("#"):
                    continue
                for ch in sym.lstrip("\u2581"):
                    if ch.isascii() and ch.isalpha():
                        bpe_ascii_letters.add(ch.upper())
        except OSError:
            pass
        if bpe_ascii_letters:
            tok_ascii_letters &= bpe_ascii_letters

    return allowed_non_ascii, frozenset(tok_ascii_letters)


def _format_hotwords(
    phrases: tuple[str, ...],
    vocab: tuple[frozenset[str], frozenset[str]] | None = None,
) -> str | None:
    """Validate and filter phrases so sherpa-onnx never fails or prints OOV text to stderr.

    Skips phrases containing sherpa-onnx hotword control syntax (``#``, ``:``, ``@``, ``/``)
    or characters not representable in ``tokens.txt`` / ``bpe.vocab``.
    """
    validated = validate_phrases(phrases)
    if not validated:
        return None
    allowed_non_ascii, allowed_ascii = vocab if vocab is not None else (None, None)
    safe: list[str] = []
    for raw in phrases:
        cleaned = " ".join(raw.split())
        if not cleaned:
            continue
        if any(ch in _HOTWORD_FORBIDDEN_CHARS for ch in raw):
            continue
        ok = True
        for ch in cleaned:
            if ch == " ":
                continue
            if ch.isascii():
                if not ch.isalpha():
                    ok = False
                    break
                if allowed_ascii is not None and ch.upper() not in allowed_ascii:
                    ok = False
                    break
            else:
                if allowed_non_ascii is not None and ch not in allowed_non_ascii:
                    ok = False
                    break
        if ok:
            safe.append(cleaned)
    return "\n".join(safe) if safe else None


def _extract_words(result_obj: Any, n_samples: int) -> tuple[TimedWord, ...]:
    tokens = getattr(result_obj, "tokens", None) or ()
    timestamps = getattr(result_obj, "timestamps", None) or ()
    if not tokens or not timestamps or len(tokens) != len(timestamps):
        return ()
    words: list[TimedWord] = []
    for idx, (tok, ts) in enumerate(zip(tokens, timestamps)):
        if not isinstance(tok, str) or not tok:
            continue
        start = max(0, min(n_samples - 1 if n_samples > 0 else 0, round(float(ts) * SAMPLE_RATE)))
        if idx + 1 < len(timestamps):
            end_s = float(timestamps[idx + 1])
            end = min(n_samples, max(start + 1, round(end_s * SAMPLE_RATE)))
        else:
            end = min(n_samples, max(start + 1, start + int(0.08 * SAMPLE_RATE)))
        words.append(TimedWord(start, end, tok))
    return tuple(words)


def _clean_sense_voice_lang(raw_lang: Any, fallback: str | None) -> str | None:
    if not isinstance(raw_lang, str) or not raw_lang.strip():
        return fallback
    cleaned = raw_lang.strip().replace("<|", "").replace("|>", "").lower()
    if cleaned in SHERPA_SENSEVOICE_LANGUAGES:
        return cleaned
    return fallback


class SherpaStreamingDecoder:
    """Incremental StreamingDecoder over a sherpa-onnx OnlineRecognizer stream."""

    def __init__(
        self,
        recognizer: Any,
        stream: Any,
        np_mod: Any,
        request: RecognitionRequest,
        *,
        default_language: str | None,
    ) -> None:
        self._recognizer = recognizer
        self._stream = stream
        self._np = np_mod
        self._request = request
        self._language = _sherpa_language_code(request.language) or default_language
        self._total_samples = 0
        self._closed = False

    def push(self, pcm: bytes) -> Recognition:
        if self._closed or self._stream is None:
            raise EngineError("engine-failed", "decoder-closed")
        if len(pcm) % 2 != 0:
            raise EngineError("invalid-audio", "odd-pcm-bytes")
        if self._request.cancelled():
            return Recognition(text="", words=(), language=self._language)
        if pcm:
            try:
                samples = self._np.frombuffer(pcm, dtype="<i2").astype(self._np.float32) / 32768.0
                self._total_samples += len(samples)
                self._stream.accept_waveform(SAMPLE_RATE, samples)
            except EngineError:
                raise
            except Exception as exc:
                raise EngineError("engine-failed", type(exc).__name__) from None
            self._decode_ready()
            if self._request.cancelled():
                return Recognition(text="", words=(), language=self._language)
        return self._read_result()

    def finish(self) -> Recognition:
        if self._closed or self._stream is None:
            raise EngineError("engine-failed", "decoder-closed")
        if self._request.cancelled():
            return Recognition(text="", words=(), language=self._language)
        try:
            tail = self._np.zeros(int(_TAIL_PADDING_SECONDS * SAMPLE_RATE), dtype=self._np.float32)
            self._stream.accept_waveform(SAMPLE_RATE, tail)
            self._stream.input_finished()
        except EngineError:
            raise
        except Exception as exc:
            raise EngineError("engine-failed", type(exc).__name__) from None
        self._decode_ready()
        if self._request.cancelled():
            return Recognition(text="", words=(), language=self._language)
        return self._read_result()

    def close(self) -> None:
        self._closed = True
        self._stream = None

    def _decode_ready(self) -> None:
        try:
            while self._recognizer.is_ready(self._stream):
                if self._request.cancelled():
                    return
                self._recognizer.decode_stream(self._stream)
        except EngineError:
            raise
        except Exception as exc:
            raise EngineError("engine-failed", type(exc).__name__) from None

    def _read_result(self) -> Recognition:
        try:
            if hasattr(self._recognizer, "get_result_all"):
                res_obj = self._recognizer.get_result_all(self._stream)
                text = str(getattr(res_obj, "text", "") or "").strip()
                words = _extract_words(res_obj, self._total_samples)
            else:
                text = str(self._recognizer.get_result(self._stream) or "").strip()
                words = ()
        except Exception as exc:
            raise EngineError("engine-failed", type(exc).__name__) from None
        return Recognition(text=text, words=words, language=self._language)


class SherpaOnnxEngine:
    """Offline sherpa-onnx engine supporting both clip and incremental streaming models."""

    def __init__(
        self,
        model: str | Path,
        *,
        language: str | None = None,
        num_threads: int = 2,
        hotwords_score: float = 1.5,
        use_hotwords: bool = False,
    ) -> None:
        try:
            import sherpa_onnx
        except ImportError:
            raise EngineError(
                "engine-unavailable",
                "sherpa-onnx-missing",
                hint=INSTALL_SHERPA,
            ) from None
        try:
            import numpy as np
        except ImportError:
            raise EngineError(
                "engine-unavailable",
                "numpy-missing",
                hint=INSTALL_NUMPY,
            ) from None

        snapshot = resolve_sherpa_snapshot(str(model))
        if snapshot is None:
            raw_key = str(model)
            known_repo = SHERPA_REPOS.get(raw_key)
            if known_repo is None and raw_key in SHERPA_MODELS:
                known_repo = raw_key
            hint = f"hf download {known_repo}" if known_repo else DOWNLOAD_SHERPA_DEFAULT
            raise EngineError("engine-unavailable", "model-not-cached", hint=hint)

        meta = inspect_sherpa_model_dir(snapshot)
        if meta is None:
            raise EngineError("engine-unavailable", "model-incomplete", hint=DOWNLOAD_SHERPA_DEFAULT)

        lang_code = _sherpa_language_code(language)
        supported_langs: tuple[str, ...] = meta["languages"]
        if lang_code is not None and lang_code not in supported_langs:
            raise EngineError(
                "engine-unavailable",
                "language-not-supported",
            )

        self._np = np
        self._sherpa = sherpa_onnx
        self._meta = meta
        self._kind: str = meta["kind"]
        self._language = lang_code
        self._num_threads = max(1, int(num_threads))
        self._hotwords_score = float(hotwords_score)
        self._hotword_vocab: tuple[frozenset[str], frozenset[str]] | None = (
            _load_hotword_vocab(meta["tokens"], meta.get("bpe_vocab"))
            if meta["phrases"]
            else None
        )
        self._recognizer: Any = None
        self._hotwords_recognizer: Any = None

        if use_hotwords and self._kind == "streaming-transducer":
            # Build only the phrase-capable recognizer at startup so phrases do not
            # load a second copy of the weights or stall the first partial.
            self._hotwords_recognizer = self._build_recognizer(use_hotwords=True)
            self._recognizer = self._hotwords_recognizer
        else:
            self._recognizer = self._build_recognizer(use_hotwords=False)

        raw_str = str(model)
        if raw_str in SHERPA_MODELS or raw_str in SHERPA_REPOS:
            label = raw_str
        else:
            # Never leak a local directory path or basename into engine info/stats.
            label = self._kind
        self.streaming: bool = bool(meta["streaming"])
        self.info = _make_engine_info(
            name=f"sherpa-onnx:{label}",
            word_times=self._kind in ("streaming-transducer", "sense-voice"),
            phrases=bool(meta["phrases"]),
            languages=supported_langs,
            max_seconds=MAX_UTTERANCE_SECONDS,
            streaming=bool(meta["streaming"]),
            streaming_final=bool(meta["streaming_final"]),
        )

    def _build_recognizer(self, *, use_hotwords: bool) -> Any:
        meta = self._meta
        kind = self._kind
        try:
            if kind == "streaming-transducer":
                kwargs: dict[str, Any] = {
                    "tokens": str(meta["tokens"]),
                    "encoder": str(meta["encoder"]),
                    "decoder": str(meta["decoder"]),
                    "joiner": str(meta["joiner"]),
                    "num_threads": self._num_threads,
                    "sample_rate": SAMPLE_RATE,
                    "feature_dim": 80,
                    "decoding_method": "modified_beam_search" if use_hotwords else "greedy_search",
                    "provider": "cpu",
                }
                if use_hotwords:
                    kwargs["hotwords_score"] = self._hotwords_score
                    if meta.get("bpe_vocab") is not None:
                        kwargs["modeling_unit"] = "cjkchar+bpe"
                        kwargs["bpe_vocab"] = str(meta["bpe_vocab"])
                    else:
                        kwargs["modeling_unit"] = "cjkchar"
                return self._sherpa.OnlineRecognizer.from_transducer(**kwargs)

            if kind == "streaming-paraformer":
                return self._sherpa.OnlineRecognizer.from_paraformer(
                    tokens=str(meta["tokens"]),
                    encoder=str(meta["encoder"]),
                    decoder=str(meta["decoder"]),
                    num_threads=self._num_threads,
                    sample_rate=SAMPLE_RATE,
                    feature_dim=80,
                    provider="cpu",
                )

            if kind == "sense-voice":
                return self._sherpa.OfflineRecognizer.from_sense_voice(
                    model=str(meta["model"]),
                    tokens=str(meta["tokens"]),
                    num_threads=self._num_threads,
                    sample_rate=SAMPLE_RATE,
                    feature_dim=80,
                    language=self._language or "auto",
                    use_itn=True,
                    provider="cpu",
                )

            if kind == "offline-paraformer":
                return self._sherpa.OfflineRecognizer.from_paraformer(
                    paraformer=str(meta["model"]),
                    tokens=str(meta["tokens"]),
                    num_threads=self._num_threads,
                    sample_rate=SAMPLE_RATE,
                    feature_dim=80,
                    provider="cpu",
                )
        except EngineError:
            raise
        except Exception as exc:
            raise EngineError("engine-unavailable", type(exc).__name__) from None
        raise EngineError("engine-unavailable", "unsupported-model-kind")

    def _get_online_recognizer(self, hotwords: str | None) -> Any:
        if hotwords and self._kind == "streaming-transducer":
            if self._hotwords_recognizer is None:
                self._hotwords_recognizer = self._build_recognizer(use_hotwords=True)
            return self._hotwords_recognizer
        return self._recognizer

    def _validate_request_language(self, language: str | None) -> str | None:
        lang = _sherpa_language_code(language) or self._language
        if lang is not None and self.info.languages and lang not in self.info.languages:
            raise EngineError("engine-unavailable", "language-not-supported")
        return lang

    def open(self, request: RecognitionRequest) -> SherpaStreamingDecoder:
        """Open an incremental streaming decoder for this utterance."""
        if self._recognizer is None:
            raise EngineError("engine-failed", "engine-closed")
        if not self.streaming:
            raise EngineError("engine-unavailable", "not-streaming-model")
        if len(request.pcm) % 2 != 0:
            raise EngineError("invalid-audio", "odd-pcm-bytes")
        lang = self._validate_request_language(request.language)
        hotwords = (
            _format_hotwords(request.phrases, self._hotword_vocab)
            if self.info.phrases
            else None
        )
        if request.phrases and not self.info.phrases:
            validate_phrases(request.phrases)
        recognizer = self._get_online_recognizer(hotwords)
        try:
            stream = (
                recognizer.create_stream(hotwords=hotwords)
                if hotwords
                else recognizer.create_stream()
            )
        except Exception as exc:
            raise EngineError("engine-failed", type(exc).__name__) from None
        decoder = SherpaStreamingDecoder(
            recognizer,
            stream,
            self._np,
            request,
            default_language=lang,
        )
        if request.pcm and not request.cancelled():
            decoder.push(request.pcm)
        return decoder

    def run(self, request: RecognitionRequest) -> Recognition:
        if self._recognizer is None:
            raise EngineError("engine-failed", "engine-closed")
        if len(request.pcm) % 2 != 0:
            raise EngineError("invalid-audio", "odd-pcm-bytes")
        if request.phrases:
            validate_phrases(request.phrases)
        lang = self._validate_request_language(request.language)
        if not request.pcm or request.cancelled():
            return Recognition(text="", words=(), language=lang)

        if self.streaming:
            empty_req = RecognitionRequest(
                pcm=b"",
                start_sample=request.start_sample,
                final=request.final,
                language=request.language,
                phrases=request.phrases,
                cancelled=request.cancelled,
            )
            decoder = self.open(empty_req)
            try:
                decoder.push(request.pcm)
                if request.cancelled():
                    return Recognition(text="", words=(), language=lang)
                return decoder.finish()
            finally:
                decoder.close()

        # Offline clip models (SenseVoice / Offline Paraformer)
        samples = self._np.frombuffer(request.pcm, dtype="<i2").astype(self._np.float32) / 32768.0
        if request.cancelled():
            return Recognition(text="", words=(), language=lang)
        try:
            stream = self._recognizer.create_stream()
            stream.accept_waveform(SAMPLE_RATE, samples)
            if request.cancelled():
                return Recognition(text="", words=(), language=lang)
            self._recognizer.decode_stream(stream)
            if request.cancelled():
                return Recognition(text="", words=(), language=lang)
            res = getattr(stream, "result", None)
            text = str(getattr(res, "text", "") or "").strip()
            detected = (
                _clean_sense_voice_lang(getattr(res, "lang", None), lang)
                if self._kind == "sense-voice"
                else lang
            )
            words = _extract_words(res, len(samples)) if res is not None else ()
        except EngineError:
            raise
        except Exception as exc:
            raise EngineError("engine-failed", type(exc).__name__) from None
        return Recognition(text=text, words=words, language=detected)

    def close(self) -> None:
        self._recognizer = None
        self._hotwords_recognizer = None


def resolve_sherpa_snapshot(model: str) -> Path | None:
    """Find a locally cached sherpa-onnx model directory without network calls."""
    from . import engines as eng_mod

    path = Path(model)
    if path.is_dir() and inspect_sherpa_model_dir(path) is not None:
        return path
    repo_id = SHERPA_REPOS.get(model, model)
    if "/" not in repo_id:
        return None
    repo_dir = eng_mod._hf_cache_dir() / ("models--" + repo_id.replace("/", "--"))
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
            cand = snapshots_dir / rev
            if inspect_sherpa_model_dir(cand) is not None:
                return cand
    for cand in sorted(snapshots_dir.iterdir(), reverse=True):
        if inspect_sherpa_model_dir(cand) is not None:
            return cand
    return None


__all__ = [
    "DOWNLOAD_SHERPA_DEFAULT",
    "INSTALL_SHERPA",
    "SHERPA_BILINGUAL_LANGUAGES",
    "SHERPA_MODELS",
    "SHERPA_REPOS",
    "SHERPA_SENSEVOICE_LANGUAGES",
    "SherpaOnnxEngine",
    "SherpaStreamingDecoder",
    "inspect_sherpa_model_dir",
    "resolve_sherpa_snapshot",
]
