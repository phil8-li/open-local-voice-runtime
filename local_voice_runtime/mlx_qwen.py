"""MLX Qwen3-ASR engine adapter for Apple Silicon.

Loads only from the local Hugging Face cache (never downloads). Uses the
direct audio-embedding slice and greedy KV-cache loop for cancellable decoding,
falling back to public ``generate`` if an mlx-audio update removes a private
method.
"""

from __future__ import annotations

import math
from pathlib import Path
import resource
import sys
from typing import Any

from .contracts import (
    EngineError,
    EngineInfo,
    MAX_UTTERANCE_SECONDS,
    Recognition,
    RecognitionRequest,
    SAMPLE_RATE,
)

MAX_PHRASES = 64
MAX_PHRASE_CHARS = 1024

INSTALL_MLX = 'pip install "open-local-voice-runtime[mlx] @ git+https://github.com/phil8-li/open-local-voice-runtime"'

QWEN_LANGUAGES: tuple[str, ...] = (
    "ar",
    "cs",
    "da",
    "de",
    "el",
    "en",
    "es",
    "fa",
    "fi",
    "fil",
    "fr",
    "hi",
    "hu",
    "id",
    "it",
    "ja",
    "ko",
    "mk",
    "ms",
    "nl",
    "pl",
    "pt",
    "ro",
    "ru",
    "sv",
    "th",
    "tr",
    "vi",
    "yue",
    "zh",
)

_NAME_TO_ISO: dict[str, str] = {
    "arabic": "ar",
    "czech": "cs",
    "danish": "da",
    "german": "de",
    "greek": "el",
    "english": "en",
    "spanish": "es",
    "persian": "fa",
    "finnish": "fi",
    "filipino": "fil",
    "french": "fr",
    "hindi": "hi",
    "hungarian": "hu",
    "indonesian": "id",
    "italian": "it",
    "japanese": "ja",
    "korean": "ko",
    "macedonian": "mk",
    "malay": "ms",
    "dutch": "nl",
    "polish": "pl",
    "portuguese": "pt",
    "romanian": "ro",
    "russian": "ru",
    "swedish": "sv",
    "thai": "th",
    "turkish": "tr",
    "vietnamese": "vi",
    "cantonese": "yue",
    "chinese": "zh",
}

_REQUIRED_PRIVATE_ATTRS = (
    "_preprocess_audio",
    "get_audio_features",
    "_build_prompt",
    "make_cache",
    "_forward_with_embeds",
    "_eos_token_ids",
    "_tokenizer",
    "model",
    "config",
)


def _normalize_iso(language: str | None) -> str | None:
    if language is None:
        return None
    cleaned = language.strip()
    if not cleaned or cleaned.lower() == "none":
        return None
    lower = cleaned.lower().replace("_", "-")
    if lower in _NAME_TO_ISO:
        return _NAME_TO_ISO[lower]
    parts = lower.split("-", 2)
    if parts[:2] == ["zh", "yue"]:
        return "yue"
    return parts[0]


def validate_phrases(phrases: tuple[str, ...] | list[str]) -> str | None:
    """Validate phrase count and total length and format for the system prompt."""
    if len(phrases) > MAX_PHRASES:
        raise ValueError(f"At most {MAX_PHRASES} phrases are allowed")
    cleaned: list[str] = []
    raw_chars = 0
    for phrase in phrases:
        if not isinstance(phrase, str):
            raise ValueError("Each phrase must be a string")
        raw_chars += len(phrase)
        item = phrase.strip()
        if item:
            cleaned.append(item)
    joined = ", ".join(cleaned)
    if raw_chars > MAX_PHRASE_CHARS or len(joined) > MAX_PHRASE_CHARS:
        raise ValueError(f"Phrases exceed the {MAX_PHRASE_CHARS}-character limit")
    return joined or None


def parse_qwen_output(
    raw: str,
    requested_language: str | None = None,
) -> tuple[str | None, str]:
    """Split ``language X<asr_text>text`` into (iso_language, text).

    ``language None`` with no text returns ``(None, "")``.
    """
    if "<asr_text>" in raw:
        prefix, _, body = raw.partition("<asr_text>")
        lang: str | None
        if prefix.startswith("language "):
            lang = _normalize_iso(prefix[len("language ") :])
        else:
            lang = _normalize_iso(requested_language)
        text = body.strip()
        if lang is None and not text:
            return None, ""
        return lang, text
    stripped = raw.strip()
    if stripped.lower() == "language none":
        return None, ""
    return _normalize_iso(requested_language), stripped


def _has_fast_path(model: Any) -> bool:
    for attr in _REQUIRED_PRIVATE_ATTRS:
        if not hasattr(model, attr):
            return False
    inner_model = getattr(model, "model", None)
    config = getattr(model, "config", None)
    if inner_model is None or not callable(getattr(inner_model, "embed_tokens", None)):
        return False
    if config is None or not hasattr(config, "audio_token_id"):
        return False
    return True


def _resolve_snapshot(model: str | Path) -> Path:
    path = Path(model)
    if path.is_dir():
        return path
    repo_id = str(model)
    try:
        from huggingface_hub import snapshot_download
    except ImportError:
        raise EngineError(
            "engine-unavailable",
            "huggingface-hub-missing",
            hint=INSTALL_MLX,
        ) from None
    try:
        resolved = snapshot_download(repo_id, local_files_only=True)
    except Exception:
        safe_hint = (
            f"hf download {repo_id}"
            if repo_id
            and not repo_id.startswith(("/", ".", "~"))
            and "\\" not in repo_id
            and ":" not in repo_id
            else "hf download mlx-community/Qwen3-ASR-0.6B-8bit"
        )
        raise EngineError(
            "engine-unavailable",
            "model-not-cached",
            hint=safe_hint,
        ) from None
    return Path(resolved)


def _load_mlx_model(snapshot_path: Path) -> tuple[Any, Any, Any]:
    try:
        import mlx.core as mx
        import numpy as np
        from mlx_audio.stt.utils import load_model
    except ImportError:
        raise EngineError(
            "engine-unavailable",
            "mlx-audio-missing",
            hint=INSTALL_MLX,
        ) from None
    loaded = load_model(str(snapshot_path))
    return loaded, mx, np


def _process_rss_mb() -> float:
    usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS reports ru_maxrss in bytes; Linux reports kilobytes.
    if sys.platform == "darwin":
        return usage / (1024.0 * 1024.0)
    return usage / 1024.0


class QwenMlxEngine:
    """Offline MLX Qwen3-ASR engine with per-token cancellation and output limits."""

    def __init__(self, model: str | Path, *, max_units_per_second: float = 14) -> None:
        if not math.isfinite(max_units_per_second) or max_units_per_second <= 0:
            raise ValueError(
                "Expected max_units_per_second to be a finite positive number"
            )
        self._max_units_per_second = float(max_units_per_second)
        self._model_label = Path(model).name if Path(model).is_dir() else str(model)

        snapshot = _resolve_snapshot(model)
        loaded, mx, np = _load_mlx_model(snapshot)
        inner = getattr(loaded, "_model", loaded)

        self._mx = mx
        self._np = np
        self._loaded = loaded
        self._model = inner
        self._rss_mb: float = _process_rss_mb()
        self._mlx_peak_mb: float = 0.0

        if _has_fast_path(inner):
            self._fast_path = True
            self._eos_ids: set[int] = set(int(tok) for tok in inner._eos_token_ids())
            engine_name = f"qwen-mlx:{self._model_label}"
        elif callable(getattr(inner, "generate", None)) or callable(
            getattr(loaded, "generate", None)
        ):
            self._fast_path = False
            self._eos_ids = set()
            engine_name = f"qwen-mlx:{self._model_label}(generate-fallback)"
        else:
            raise EngineError(
                "engine-unavailable",
                "incompatible-mlx-model",
                hint=INSTALL_MLX,
            )

        self.info = EngineInfo(
            name=engine_name,
            word_times=False,
            phrases=True,
            languages=QWEN_LANGUAGES,
            max_seconds=MAX_UTTERANCE_SECONDS,
        )
        self._record_memory()

    def _record_memory(self) -> None:
        self._rss_mb = _process_rss_mb()
        get_peak = getattr(self._mx, "get_peak_memory", None)
        if callable(get_peak):
            try:
                self._mlx_peak_mb = float(get_peak()) / (1024.0 * 1024.0)
            except Exception:
                pass

    def memory_stats(self) -> dict[str, float]:
        """Return process max RSS and MLX peak memory in MiB."""
        self._record_memory()
        return {
            "rss_mb": round(self._rss_mb, 1),
            "mlx_peak_mb": round(self._mlx_peak_mb, 1),
        }

    def _token_limit(self, pcm_bytes: int) -> int:
        seconds = pcm_bytes / (2.0 * SAMPLE_RATE)
        return max(32, int(32.0 + self._max_units_per_second * seconds))

    def run(self, request: RecognitionRequest) -> Recognition:
        if self._model is None:
            raise EngineError("engine-failed", "engine-closed")
        if len(request.pcm) % 2 != 0:
            raise EngineError("invalid-audio", "odd-pcm-bytes")

        system_prompt = validate_phrases(request.phrases)
        if not request.pcm:
            return Recognition(
                text="", words=(), language=_normalize_iso(request.language)
            )
        if request.cancelled():
            return Recognition(text="", words=(), language=None)

        token_limit = self._token_limit(len(request.pcm))
        audio = (
            self._np.frombuffer(request.pcm, dtype="<i2").astype(self._np.float32)
            / 32768.0
        )

        try:
            if self._fast_path:
                result = self._run_fast(audio, request, system_prompt, token_limit)
            else:
                result = self._run_fallback(audio, request, system_prompt, token_limit)
        finally:
            self._record_memory()
            if request.final:
                clear = getattr(self._mx, "clear_cache", None)
                if callable(clear):
                    clear()
        return result

    def _run_fast(
        self,
        audio: Any,
        request: RecognitionRequest,
        system_prompt: str | None,
        token_limit: int,
    ) -> Recognition:
        mx = self._mx
        m = self._model

        features, attn_mask, num_audio = m._preprocess_audio(audio)
        if request.cancelled():
            return Recognition(text="", words=(), language=None)

        audio_feats = m.get_audio_features(features, attn_mask)
        mx.eval(audio_feats)
        if request.cancelled():
            return Recognition(text="", words=(), language=None)

        prompt_ids = m._build_prompt(num_audio, request.language, system_prompt)
        embeds = m.model.embed_tokens(prompt_ids)
        ids_row = (
            prompt_ids[0].tolist()
            if hasattr(prompt_ids[0], "tolist")
            else list(prompt_ids[0])
        )
        audio_token_id = m.config.audio_token_id
        try:
            audio_pos = ids_row.index(audio_token_id)
        except ValueError:
            raise EngineError("engine-failed", "missing-audio-token") from None

        if getattr(audio_feats, "ndim", 2) == 2:
            audio_slice = audio_feats[None].astype(embeds.dtype)
        else:
            audio_slice = audio_feats.astype(embeds.dtype)
        n_feats = int(audio_slice.shape[1])
        embeds = mx.concatenate(
            [embeds[:, :audio_pos], audio_slice, embeds[:, audio_pos + n_feats :]],
            axis=1,
        )

        cache = m.make_cache()
        logits = m._forward_with_embeds(embeds, cache)[:, -1]
        token = mx.argmax(logits, axis=-1)
        mx.eval(token)

        generated: list[int] = []
        while True:
            if request.cancelled():
                return Recognition(text="", words=(), language=None)
            token_id = int(token.item())
            if token_id in self._eos_ids:
                break
            if len(generated) >= token_limit:
                raise EngineError("engine-failed", "output-limit")
            generated.append(token_id)
            next_embeds = m.model.embed_tokens(token[None])
            logits = m._forward_with_embeds(next_embeds, cache)[:, -1]
            token = mx.argmax(logits, axis=-1)

        raw_text = m._tokenizer.decode(generated)
        lang, text = parse_qwen_output(raw_text, requested_language=request.language)
        return Recognition(text=text, words=(), language=lang)

    def _run_fallback(
        self,
        audio: Any,
        request: RecognitionRequest,
        system_prompt: str | None,
        token_limit: int,
    ) -> Recognition:
        target = (
            self._model
            if callable(getattr(self._model, "generate", None))
            else self._loaded
        )
        kwargs: dict[str, Any] = {
            "max_tokens": token_limit + 1,
            "temperature": 0.0,
            "language": request.language,
            "verbose": False,
        }
        if system_prompt is not None:
            kwargs["system_prompt"] = system_prompt
        output = target.generate(audio, **kwargs)
        gen_tokens = getattr(output, "generation_tokens", None)
        if isinstance(gen_tokens, int) and gen_tokens > token_limit:
            raise EngineError("engine-failed", "output-limit")
        raw_text = output.text if hasattr(output, "text") else str(output)
        out_lang = getattr(output, "language", None)
        lang, text = parse_qwen_output(
            raw_text, requested_language=out_lang or request.language
        )
        return Recognition(text=text, words=(), language=lang)

    def close(self) -> None:
        self._model = None
        self._loaded = None
        clear = getattr(self._mx, "clear_cache", None)
        if callable(clear):
            try:
                clear()
            except Exception:
                pass


__all__ = [
    "MAX_PHRASES",
    "MAX_PHRASE_CHARS",
    "QWEN_LANGUAGES",
    "QwenMlxEngine",
    "parse_qwen_output",
    "validate_phrases",
]
