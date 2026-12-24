"""Tests for engine probing, selection, SegmentEngine, and QwenMlxEngine."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
import importlib.util
import json
import os
from pathlib import Path
import pickle
import struct
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from local_voice import SAMPLE_RATE, TimedWord
from local_voice_runtime.contracts import (
    EngineError,
    EngineInfo,
    LiveOptions,
    Recognition,
    RecognitionRequest,
)
from local_voice_runtime import engines as eng_mod
from local_voice_runtime import mlx_qwen as qwen_mod
from local_voice_runtime.engines import (
    EngineStatus,
    SegmentEngine,
    probe_engines,
    select_engine,
)
from local_voice_runtime.live import LiveSession
from local_voice_runtime.mlx_qwen import (
    QwenMlxEngine,
    parse_qwen_output,
    validate_phrases,
)


def _pcm_seconds(seconds: float) -> bytes:
    return b"\x00\x00" * int(seconds * SAMPLE_RATE)


class _FakeArray:
    """Minimal tensor stand-in so QwenMlxEngine unit tests run without mlx or numpy."""

    def __init__(self, data: list[list[int]] | list[int] | int) -> None:
        self.data = data

    @property
    def ndim(self) -> int:
        if isinstance(self.data, list):
            if self.data and isinstance(self.data[0], list):
                if self.data[0] and isinstance(self.data[0][0], list):
                    return 3
                return 2
            return 1
        return 0

    @property
    def shape(self) -> tuple[int, ...]:
        if not isinstance(self.data, list):
            return ()
        if not self.data or not isinstance(self.data[0], list):
            return (len(self.data),)
        if not self.data[0] or not isinstance(self.data[0][0], list):
            return (len(self.data), len(self.data[0]))
        return (len(self.data), len(self.data[0]), len(self.data[0][0]))

    @property
    def dtype(self) -> str:
        return "float32"

    def astype(self, _dtype: object) -> _FakeArray:
        return self

    def item(self) -> int:
        val: object = self.data
        while isinstance(val, list):
            val = val[0]
        assert isinstance(val, int)
        return val

    def tolist(self) -> object:
        return self.data

    def __len__(self) -> int:
        return len(self.data) if isinstance(self.data, list) else 0

    def __truediv__(self, _other: float) -> _FakeArray:
        return self

    def __getitem__(self, key: object) -> _FakeArray:
        if key is None:
            return _FakeArray([self.data])  # type: ignore[list-item]
        if isinstance(key, int):
            return _FakeArray(self.data[key])  # type: ignore[index]
        if isinstance(key, tuple):
            # Handle embeds[:, slice] or logits[:, -1]
            _, col = key
            if isinstance(col, slice):
                return _FakeArray([row[col] for row in self.data])  # type: ignore[union-attr, index]
            return _FakeArray([row[col] for row in self.data])  # type: ignore[union-attr, index]
        return self


class _FakeNp:
    float32 = "float32"

    @staticmethod
    def frombuffer(buf: bytes, dtype: str = "<i2") -> _FakeArray:
        count = len(buf) // 2
        return _FakeArray(list(struct.unpack(f"<{count}h", buf)))


class _FakeMx:
    def __init__(self) -> None:
        self.clear_cache_calls = 0
        self.cache_limit_bytes: int | None = None
        self.peak_bytes = 512 * 1024 * 1024
        self.cache_bytes = 16 * 1024 * 1024

    @staticmethod
    def eval(*_args: object) -> None:
        return None

    @staticmethod
    def concatenate(arrays: list[_FakeArray], axis: int = 1) -> _FakeArray:
        merged: list[int] = []
        for arr in arrays:
            row = (
                arr.data[0]
                if isinstance(arr.data, list)
                and arr.data
                and isinstance(arr.data[0], list)
                else arr.data
            )
            if isinstance(row, list):
                merged.extend(row)  # type: ignore[arg-type]
        return _FakeArray([merged])

    @staticmethod
    def argmax(logits: _FakeArray, axis: int = -1) -> _FakeArray:
        return _FakeArray([logits.item()])

    def clear_cache(self) -> None:
        self.clear_cache_calls += 1

    def set_cache_limit(self, limit_bytes: int) -> None:
        self.cache_limit_bytes = limit_bytes

    def get_peak_memory(self) -> int:
        return self.peak_bytes

    def get_cache_memory(self) -> int:
        return self.cache_bytes


class _FakeConfig:
    audio_token_id = 999


class _FakeTokenizer:
    def __init__(self, vocab: dict[int, str]) -> None:
        self._vocab = vocab

    def decode(self, ids: list[int]) -> str:
        return "".join(self._vocab.get(i, "") for i in ids)


class _FakeInnerEmbeds:
    @staticmethod
    def embed_tokens(ids: _FakeArray) -> _FakeArray:
        if ids.ndim == 1:
            return _FakeArray([ids.data])  # type: ignore[list-item]
        return ids


class _FakeFastQwenModel:
    def __init__(
        self, token_stream: list[int], vocab: dict[int, str], eos: int = 0
    ) -> None:
        self._stream = list(token_stream)
        self._cursor = 0
        self._eos = eos
        self._tokenizer = _FakeTokenizer(vocab)
        self.model = _FakeInnerEmbeds()
        self.config = _FakeConfig()
        self.last_system_prompt: str | None = None
        self.last_language: str | None = None
        self.forward_calls = 0

    def _eos_token_ids(self) -> set[int]:
        return {self._eos}

    def _preprocess_audio(
        self, audio: _FakeArray
    ) -> tuple[_FakeArray, _FakeArray, int]:
        return audio, audio, 2

    def get_audio_features(self, _f: _FakeArray, _m: _FakeArray) -> _FakeArray:
        return _FakeArray([[10], [11]])

    def _build_prompt(
        self, num_audio: int, language: str | None, system_prompt: str | None
    ) -> _FakeArray:
        self.last_language = language
        self.last_system_prompt = system_prompt
        return _FakeArray([[1, 999, 999, 2]])

    def make_cache(self) -> dict[str, int]:
        self._cursor = 0
        return {}

    def _forward_with_embeds(
        self, _embeds: _FakeArray, _cache: dict[str, int]
    ) -> _FakeArray:
        self.forward_calls += 1
        if self._cursor < len(self._stream):
            tok = self._stream[self._cursor]
            self._cursor += 1
        else:
            tok = self._eos
        return _FakeArray([[tok]])


@dataclass
class _FakeGenerateOutput:
    text: str
    language: list[str] | str | None = None
    generation_tokens: int = 5


class _FakeFallbackQwenModel:
    """Missing private methods so QwenMlxEngine must use the public generate fallback."""

    def __init__(self, output: _FakeGenerateOutput) -> None:
        self._output = output
        self.last_kwargs: dict[str, object] = {}

    def generate(self, _audio: object, **kwargs: object) -> _FakeGenerateOutput:
        self.last_kwargs = dict(kwargs)
        return self._output


class FakeSegmentRecognizer:
    def __init__(self, words: list[TimedWord]) -> None:
        self.words = words
        self.prompts: list[str] = []
        self.closed = False

    def recognize(self, pcm: bytes, *, initial_prompt: str) -> list[TimedWord]:
        self.prompts.append(initial_prompt)
        return list(self.words)

    def close(self) -> None:
        self.closed = True


class SegmentEngineTests(unittest.TestCase):
    def test_wraps_fake_recognizer_with_empty_initial_prompt(self) -> None:
        rec = FakeSegmentRecognizer(
            [TimedWord(0, 1600, " hello"), TimedWord(1600, 3200, " world")]
        )
        info = EngineInfo(
            name="fake", word_times=True, phrases=False, languages=("en",)
        )
        engine = SegmentEngine(rec, info)

        res = engine.run(
            RecognitionRequest(pcm=_pcm_seconds(0.5), start_sample=0, final=True)
        )
        self.assertEqual(res.text, "hello world")
        self.assertEqual(len(res.words), 2)
        self.assertEqual(res.language, "en")
        self.assertEqual(rec.prompts, [""])

        # Empty PCM returns empty result without calling recognizer.
        empty = engine.run(RecognitionRequest(pcm=b"", start_sample=0))
        self.assertEqual(empty.text, "")
        self.assertEqual(len(rec.prompts), 1)

        # Odd PCM bytes raise invalid-audio.
        with self.assertRaises(EngineError) as ctx:
            engine.run(RecognitionRequest(pcm=b"\x00\x01\x02", start_sample=0))
        self.assertEqual(ctx.exception.code, "invalid-audio")

        engine.close()
        self.assertTrue(rec.closed)

    @unittest.skipUnless(
        importlib.util.find_spec("pocketsphinx") is not None,
        "pocketsphinx not installed",
    )
    def test_wraps_real_pocketsphinx_recognizer(self) -> None:
        from local_voice import PocketSphinxRecognizer

        info = EngineInfo(
            name="pocketsphinx", word_times=True, phrases=False, languages=("en",)
        )
        engine = SegmentEngine(PocketSphinxRecognizer(), info)
        res = engine.run(
            RecognitionRequest(pcm=_pcm_seconds(0.5), start_sample=0, final=True)
        )
        self.assertIsInstance(res, Recognition)
        self.assertEqual(res.language, "en")
        engine.close()


class QwenAdapterTests(unittest.TestCase):
    def _make_engine(
        self, fake_model: object, fake_mx: _FakeMx | None = None
    ) -> tuple[QwenMlxEngine, _FakeMx]:
        mx = fake_mx or _FakeMx()
        with (
            mock.patch.object(
                qwen_mod, "_resolve_snapshot", return_value=Path("/fake/snapshot")
            ),
            mock.patch.object(
                qwen_mod, "_load_mlx_model", return_value=(fake_model, mx, _FakeNp())
            ),
        ):
            engine = QwenMlxEngine("mlx-community/Qwen3-ASR-0.6B-8bit")
        return engine, mx

    def test_language_tag_parsing(self) -> None:
        self.assertEqual(
            parse_qwen_output("language English<asr_text>hello world"),
            ("en", "hello world"),
        )
        self.assertEqual(
            parse_qwen_output("language Chinese<asr_text>你好世界"), ("zh", "你好世界")
        )
        self.assertEqual(parse_qwen_output("language None<asr_text>"), (None, ""))
        self.assertEqual(parse_qwen_output("language None"), (None, ""))
        self.assertEqual(
            parse_qwen_output("hello", requested_language="en-US"), ("en", "hello")
        )

    def test_fast_path_decodes_and_clears_cache_only_on_final(self) -> None:
        vocab = {1: "language English", 2: "<asr_text>", 3: "hello", 4: " world"}
        fake = _FakeFastQwenModel([1, 2, 3, 4, 0], vocab)
        engine, mx = self._make_engine(fake)

        self.assertEqual(engine.info.name, "qwen-mlx:mlx-community/Qwen3-ASR-0.6B-8bit")
        self.assertTrue(engine.info.phrases)

        res_partial = engine.run(
            RecognitionRequest(
                pcm=_pcm_seconds(1.0),
                start_sample=0,
                final=False,
                phrases=("Cloud", "MLX"),
            )
        )
        self.assertEqual(res_partial.text, "hello world")
        self.assertEqual(res_partial.language, "en")
        self.assertEqual(fake.last_system_prompt, "Cloud, MLX")
        self.assertEqual(mx.clear_cache_calls, 0)

        res_final = engine.run(
            RecognitionRequest(pcm=_pcm_seconds(1.0), start_sample=0, final=True)
        )
        self.assertEqual(res_final.text, "hello world")
        self.assertEqual(mx.clear_cache_calls, 1)

        stats = engine.memory_stats()
        self.assertGreater(stats["rss_mb"], 0)
        self.assertEqual(stats["mlx_peak_mb"], 512.0)
        self.assertEqual(stats["mlx_cache_mb"], 16.0)
        self.assertIn("peak_footprint_mb", stats)
        self.assertEqual(mx.cache_limit_bytes, 128 * 1024 * 1024)

    def test_cancel_at_token_k(self) -> None:
        vocab = {i: f"w{i} " for i in range(1, 25)}
        fake = _FakeFastQwenModel(list(range(1, 25)) + [0], vocab)
        engine, _ = self._make_engine(fake)

        checks = 0

        def cancelled() -> bool:
            nonlocal checks
            checks += 1
            # 3 pre-loop checks + 3 emitted tokens -> cancel before token 4.
            return checks > 6

        res = engine.run(
            RecognitionRequest(
                pcm=_pcm_seconds(1.0), start_sample=0, cancelled=cancelled
            )
        )
        self.assertEqual(res.text, "")
        self.assertLessEqual(fake.forward_calls, 5)

    def test_output_limit_raises_engine_failed(self) -> None:
        # 1.0 s audio -> limit = 32 + 14 * 1 = 46 tokens; repeating loop raises at token_limit.
        vocab = {1: "a"}
        fake = _FakeFastQwenModel([1] * 60, vocab, eos=0)
        engine, _ = self._make_engine(fake)

        with self.assertRaises(EngineError) as ctx:
            engine.run(
                RecognitionRequest(pcm=_pcm_seconds(1.0), start_sample=0, final=True)
            )
        self.assertEqual(ctx.exception.code, "engine-failed")
        self.assertEqual(ctx.exception.detail, "output-limit")

        # Dense non-repeating script (e.g. fast Hindi at ~18 tok/s over 2 s = 68 tokens > 60 soft limit)
        # must succeed without false output-limit, while exceeding hard limit (88) still fails.
        dense_stream = list(range(1, 69)) + [0]
        dense_vocab = {i: f"t{i}" for i in range(1, 100)}
        dense_engine, _ = self._make_engine(
            _FakeFastQwenModel(dense_stream, dense_vocab, eos=0)
        )
        res = dense_engine.run(
            RecognitionRequest(pcm=_pcm_seconds(2.0), start_sample=0, final=True)
        )
        self.assertTrue(res.text.startswith("t1"))

        runaway_stream = list(range(1, 100)) + [0]
        runaway_engine, _ = self._make_engine(
            _FakeFastQwenModel(runaway_stream, dense_vocab, eos=0)
        )
        with self.assertRaises(EngineError) as ctx2:
            runaway_engine.run(
                RecognitionRequest(pcm=_pcm_seconds(2.0), start_sample=0, final=True)
            )
        self.assertEqual(ctx2.exception.detail, "output-limit")

    def test_very_short_audio_returns_empty_instead_of_crashing(self) -> None:
        fake = _FakeFastQwenModel([0], {})
        engine, _ = self._make_engine(fake)
        for n_samples in (1, 80, 159):
            res = engine.run(
                RecognitionRequest(
                    pcm=b"\x00\x00" * n_samples, start_sample=0, final=True
                )
            )
            self.assertEqual(res.text, "")
            self.assertEqual(fake.forward_calls, 0)

    def test_phrases_limits(self) -> None:
        self.assertEqual(validate_phrases(("alpha", " beta ")), "alpha, beta")
        # A session accepts these, so an engine must too: what it puts between them does not count.
        for most in (("a" * 512, "b" * 512), ("c" * 16,) * 64):
            LiveOptions(phrases=most)
            self.assertEqual(validate_phrases(most), ", ".join(most))
        with self.assertRaises(ValueError):
            validate_phrases(tuple(f"p{i}" for i in range(65)))
        with self.assertRaises(ValueError):
            validate_phrases(("x" * 1025,))

        fake = _FakeFastQwenModel([0], {})
        engine, _ = self._make_engine(fake)
        with self.assertRaises(ValueError):
            engine.run(
                RecognitionRequest(
                    pcm=_pcm_seconds(0.5),
                    start_sample=0,
                    phrases=tuple(f"w{i}" for i in range(65)),
                )
            )
        with self.assertRaises(ValueError):
            engine.run(
                RecognitionRequest(
                    pcm=_pcm_seconds(0.5), start_sample=0, phrases=("a" * 1025,)
                )
            )

    def test_private_methods_absent_uses_public_generate_fallback(self) -> None:
        # mlx-audio 0.6.9 returns STTOutput.language as a list of strings (e.g. ["Chinese"] or []).
        fake = _FakeFallbackQwenModel(
            _FakeGenerateOutput(text="测试", language=["Chinese"], generation_tokens=4)
        )
        engine, mx = self._make_engine(fake)

        self.assertIn("generate-fallback", engine.info.name)
        res = engine.run(
            RecognitionRequest(
                pcm=_pcm_seconds(1.0), start_sample=0, final=True, phrases=("测试",)
            )
        )
        self.assertEqual(res.text, "测试")
        self.assertEqual(res.language, "zh")
        self.assertEqual(fake.last_kwargs.get("system_prompt"), "测试")
        self.assertEqual(mx.clear_cache_calls, 1)

        # Empty list language also works without AttributeError.
        empty_lang_fake = _FakeFallbackQwenModel(
            _FakeGenerateOutput(text="hello", language=[], generation_tokens=2)
        )
        empty_lang_engine, _ = self._make_engine(empty_lang_fake)
        res2 = empty_lang_engine.run(
            RecognitionRequest(
                pcm=_pcm_seconds(1.0), start_sample=0, final=True, language="en"
            )
        )
        self.assertEqual(res2.text, "hello")
        self.assertEqual(res2.language, "en")

        # Output limit also caught on fallback path.
        loop_fake = _FakeFallbackQwenModel(
            _FakeGenerateOutput(
                text="loop", language=["English"], generation_tokens=999
            )
        )
        loop_engine, _ = self._make_engine(loop_fake)
        with self.assertRaises(EngineError) as ctx:
            loop_engine.run(RecognitionRequest(pcm=_pcm_seconds(1.0), start_sample=0))
        self.assertEqual(ctx.exception.detail, "output-limit")


    def test_the_model_gets_a_language_that_it_knows(self) -> None:
        """An unknown name went into the prompt as it was, and came back as the language of the text."""
        fast = _FakeFastQwenModel([3, 0], {3: "text"})
        slow = _FakeFallbackQwenModel(_FakeGenerateOutput(text="text", language=[]))
        for fake, sent in ((fast, lambda: fast.last_language), (slow, lambda: slow.last_kwargs["language"])):
            engine, _ = self._make_engine(fake)
            for language, code in (
                ("Mandarin", "zh"), ("Farsi", "fa"), ("Chinese", "zh"), ("en_US", "en"), ("zh-yue", "yue"), (None, None),
            ):
                result = engine.run(RecognitionRequest(pcm=_pcm_seconds(1.0), start_sample=0, language=language))
                self.assertEqual((sent(), result.language), (code, code), language)
            with self.assertRaises(EngineError) as ctx:
                engine.run(RecognitionRequest(pcm=_pcm_seconds(1.0), start_sample=0, language="klingon"))
            self.assertEqual((ctx.exception.code, ctx.exception.detail), ("engine-unavailable", "language klingon not supported"))


class EngineSelectionTableTests(unittest.TestCase):
    def _run_machine(
        self,
        *,
        apple_silicon: bool,
        modules: set[str],
        cached_repos: set[str],
        ram_mb: int,
        kwargs: dict[str, object] | None = None,
    ) -> object:
        def fake_has_module(name: str) -> bool:
            return name in modules

        def fake_find_snapshot(repo_id: str, _req: tuple[str, ...]) -> Path | None:
            return Path(f"/cache/{repo_id}") if repo_id in cached_repos else None

        with (
            mock.patch.object(eng_mod, "_is_apple_silicon", return_value=apple_silicon),
            mock.patch.object(eng_mod, "_has_module", side_effect=fake_has_module),
            mock.patch.object(
                eng_mod, "_find_cached_hf_snapshot", side_effect=fake_find_snapshot
            ),
            mock.patch.object(eng_mod, "_physical_memory_mb", return_value=ram_mb),
        ):
            return select_engine(**(kwargs or {}))  # type: ignore[arg-type]

    def test_twelve_machine_selection_matrix(self) -> None:
        q17 = "mlx-community/Qwen3-ASR-1.7B-8bit"
        q06 = "mlx-community/Qwen3-ASR-0.6B-8bit"
        w_med = "Systran/faster-whisper-medium"
        w_sm = "Systran/faster-whisper-small"
        w_base = "Systran/faster-whisper-base"
        w_base_en = "Systran/faster-whisper-base.en"

        cases: list[tuple[str, dict[str, object], object]] = [
            # 1. Apple Silicon 48 GB with both Qwen models -> picks largest Qwen (1.7B)
            (
                "m01_mac_48gb_qwen_both",
                dict(
                    apple_silicon=True,
                    modules={"mlx_audio", "faster_whisper", "pocketsphinx"},
                    cached_repos={q17, q06, w_sm},
                    ram_mb=49152,
                ),
                ("_build_qwen_mlx", (q17,)),
            ),
            # 2. Apple Silicon 12 GB (budget 3072 MB) -> Qwen 1.7B too big (3628 MB), picks Qwen 0.6B (2160 MB)
            (
                "m02_mac_12gb_qwen_06b",
                dict(
                    apple_silicon=True,
                    modules={"mlx_audio"},
                    cached_repos={q17, q06},
                    ram_mb=12288,
                ),
                ("_build_qwen_mlx", (q06,)),
            ),
            # 3. Apple Silicon 4 GB (budget 1024 MB) -> Qwen 0.6B too big, picks faster-whisper small
            (
                "m03_mac_4gb_whisper_small",
                dict(
                    apple_silicon=True,
                    modules={"mlx_audio", "faster_whisper"},
                    cached_repos={q06, w_sm},
                    ram_mb=4096,
                ),
                ("_build_faster_whisper", ("small",)),
            ),
            # 4. Apple Silicon 16 GB, mlx_audio present but no Qwen cached -> falls back to cached whisper medium
            (
                "m04_mac_no_qwen_cache_uses_whisper",
                dict(
                    apple_silicon=True,
                    modules={"mlx_audio", "faster_whisper"},
                    cached_repos={w_med, w_sm},
                    ram_mb=16384,
                ),
                ("_build_faster_whisper", ("medium",)),
            ),
            # 5. Linux x86_64 16 GB, faster-whisper medium+small+base -> picks largest fitting (medium)
            (
                "m05_linux_16gb_whisper_medium",
                dict(
                    apple_silicon=False,
                    modules={"faster_whisper", "pocketsphinx"},
                    cached_repos={w_med, w_sm, w_base},
                    ram_mb=16384,
                ),
                ("_build_faster_whisper", ("medium",)),
            ),
            # 6. Linux x86_64 4 GB (budget 1024 MB) -> medium too big, picks small
            (
                "m06_linux_4gb_whisper_small",
                dict(
                    apple_silicon=False,
                    modules={"faster_whisper"},
                    cached_repos={w_med, w_sm, w_base},
                    ram_mb=4096,
                ),
                ("_build_faster_whisper", ("small",)),
            ),
            # 7. Linux x86_64 2 GB (budget 512 MB) -> small too big, picks base
            (
                "m07_linux_2gb_whisper_base",
                dict(
                    apple_silicon=False,
                    modules={"faster_whisper"},
                    cached_repos={w_sm, w_base},
                    ram_mb=2048,
                ),
                ("_build_faster_whisper", ("base",)),
            ),
            # 8. Linux 16 GB, only base.en cached + language=None -> skips .en model, uses pocketsphinx
            (
                "m08_linux_en_only_cache_auto_falls_to_ps",
                dict(
                    apple_silicon=False,
                    modules={"faster_whisper", "pocketsphinx"},
                    cached_repos={w_base_en},
                    ram_mb=16384,
                ),
                ("_build_pocketsphinx", ()),
            ),
            # 9. Linux 16 GB, only base.en cached + language='en' -> selects faster-whisper base.en
            (
                "m09_linux_en_only_cache_with_en_lang",
                dict(
                    apple_silicon=False,
                    modules={"faster_whisper", "pocketsphinx"},
                    cached_repos={w_base_en},
                    ram_mb=16384,
                    kwargs={"language": "en"},
                ),
                ("_build_faster_whisper", ("base.en",)),
            ),
            # 10. Linux 16 GB, only pocketsphinx + language='zh' -> error with whisper install hint
            (
                "m10_linux_ps_only_zh_fails",
                dict(
                    apple_silicon=False,
                    modules={"pocketsphinx"},
                    cached_repos=set(),
                    ram_mb=16384,
                    kwargs={"language": "zh"},
                ),
                (
                    "ERROR",
                    eng_mod.INSTALL_WHISPER,
                ),
            ),
            # 11. Linux 16 GB, only pocketsphinx + phrases=True -> error with whisper install hint
            (
                "m11_linux_ps_only_phrases_fails",
                dict(
                    apple_silicon=False,
                    modules={"pocketsphinx"},
                    cached_repos=set(),
                    ram_mb=16384,
                    kwargs={"phrases": True},
                ),
                (
                    "ERROR",
                    eng_mod.INSTALL_WHISPER,
                ),
            ),
            # 12. Apple Silicon 16 GB, nothing installed -> error with mlx install hint
            (
                "m12_mac_empty_fails_with_mlx_hint",
                dict(
                    apple_silicon=True, modules=set(), cached_repos=set(), ram_mb=16384
                ),
                (
                    "ERROR",
                    eng_mod.INSTALL_MLX,
                ),
            ),
        ]

        self.assertEqual(len(cases), 12)
        for label, machine, expected in cases:
            with self.subTest(machine=label):
                exp_kind, exp_val = expected  # type: ignore[misc]
                if exp_kind == "ERROR":
                    with self.assertRaises(EngineError) as ctx:
                        self._run_machine(**machine)  # type: ignore[arg-type]
                    self.assertEqual(ctx.exception.code, "engine-unavailable")
                    self.assertEqual(ctx.exception.hint, exp_val)
                else:
                    factory = self._run_machine(**machine)  # type: ignore[arg-type]
                    self.assertIsInstance(factory, partial)
                    assert isinstance(factory, partial)
                    self.assertEqual(factory.func.__name__, exp_kind)
                    self.assertEqual(factory.args, exp_val)
                    # Factory must survive pickle round-trip for process isolation.
                    restored = pickle.loads(pickle.dumps(factory))
                    self.assertEqual(restored.func.__name__, exp_kind)
                    self.assertEqual(restored.args, exp_val)

    def test_explicit_missing_model_hint_never_downloads(self) -> None:
        with self.assertRaises(EngineError) as ctx:
            self._run_machine(
                apple_silicon=True,
                modules={"mlx_audio"},
                cached_repos=set(),
                ram_mb=16384,
                kwargs={
                    "name": "qwen-mlx",
                    "model": "mlx-community/Qwen3-ASR-0.6B-8bit",
                },
            )
        self.assertEqual(ctx.exception.code, "engine-unavailable")
        self.assertEqual(
            ctx.exception.hint, "hf download mlx-community/Qwen3-ASR-0.6B-8bit"
        )

        # Missing local path never echoes filesystem path in hint.
        with self.assertRaises(EngineError) as ctx2:
            self._run_machine(
                apple_silicon=False,
                modules={"faster_whisper"},
                cached_repos=set(),
                ram_mb=16384,
                kwargs={
                    "name": "faster-whisper",
                    "model": "/private/secret/missing-model",
                },
            )
        self.assertNotIn("secret", ctx2.exception.hint)

        # English-only whisper model is rejected for Mandarin even in auto mode.
        with self.assertRaises(EngineError) as ctx3:
            self._run_machine(
                apple_silicon=False,
                modules={"faster_whisper"},
                cached_repos={"Systran/faster-whisper-base.en"},
                ram_mb=16384,
                kwargs={"name": "auto", "model": "base.en", "language": "zh"},
            )
        self.assertEqual(ctx3.exception.code, "engine-unavailable")

    def test_probe_engines_is_fast_and_offline(self) -> None:
        t0 = time.perf_counter()
        statuses = probe_engines()
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 1.0)
        self.assertEqual(
            [s.name for s in statuses], ["qwen-mlx", "faster-whisper", "pocketsphinx"]
        )
        for status in statuses:
            self.assertIsInstance(status, EngineStatus)

    def test_no_bare_pypi_pip_install_in_shipped_files(self) -> None:
        """Package is not registered on PyPI: all shipped text files must use direct git+https URLs."""
        import re

        bare_re = re.compile(
            r"""pip\s+install\s+(?:-[^\s]+\s+)*["']?open-local-voice-runtime(?:\[[^\]]+\])?(?!\s*@\s*git\+)(?:["']|\s|$)"""
        )
        repo_root = Path(__file__).resolve().parent
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "ls-files"],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            paths = [repo_root / rel for rel in proc.stdout.splitlines() if rel.strip()]
        else:
            skip_dirs = {".git", "node_modules", "__pycache__", ".venv", "dist"}
            paths = [
                p
                for p in repo_root.rglob("*")
                if p.is_file() and not any(part in skip_dirs for part in p.parts)
            ]

        offenders: list[str] = []
        for path in paths:
            if not path.is_file():
                continue
            raw = path.read_bytes()
            if b"\x00" in raw:
                continue
            text = raw.decode("utf-8", errors="ignore")
            for lineno, line in enumerate(text.splitlines(), 1):
                if bare_re.search(line):
                    offenders.append(f"{path.relative_to(repo_root)}:{lineno}")
        self.assertIn(
            "@ git+https://github.com/phil8-li/open-local-voice-runtime",
            eng_mod.INSTALL_MLX,
        )
        self.assertIn(
            "@ git+https://github.com/phil8-li/open-local-voice-runtime",
            eng_mod.INSTALL_WHISPER,
        )
        self.assertEqual(offenders, [], f"Bare PyPI pip install found: {offenders}")

    def test_selection_hints_respect_budget_and_cache(self) -> None:
        q06 = "mlx-community/Qwen3-ASR-0.6B-8bit"
        q17 = "mlx-community/Qwen3-ASR-1.7B-8bit"
        w_sm = "Systran/faster-whisper-small"
        w_tiny = "Systran/faster-whisper-tiny"

        # 8 GB Mac (budget 2048 MB) must not pick 0.6B (needs 2160 MB).
        with self.assertRaises(EngineError) as ctx_8gb:
            self._run_machine(
                apple_silicon=True,
                modules={"mlx_audio"},
                cached_repos={q06},
                ram_mb=8192,
                kwargs={"name": "qwen-mlx"},
            )
        self.assertIn("increase memory_mb", ctx_8gb.exception.hint)
        self.assertNotIn("hf download", ctx_8gb.exception.hint)

        cases = [
            ({q06}, 1500, {"name": "qwen-mlx"}, "increase memory_mb"),
            ({q17}, 1500, {"name": "qwen-mlx"}, "increase memory_mb"),
            ({q17}, 3000, {"name": "qwen-mlx"}, f"hf download {q06}"),
            ({w_sm}, 300, {"name": "faster-whisper"}, f"hf download {w_tiny}"),
            ({w_tiny}, 200, {"name": "faster-whisper"}, "increase memory_mb"),
        ]
        for cached, budget, kw, expected_substr in cases:
            with self.subTest(cached=cached, budget=budget, kw=kw):
                with self.assertRaises(EngineError) as ctx:
                    self._run_machine(
                        apple_silicon=True,
                        modules={"mlx_audio", "faster_whisper"},
                        cached_repos=cached,
                        ram_mb=budget * 4,
                        kwargs={"memory_mb": budget, **kw},
                    )
                self.assertIn(expected_substr, ctx.exception.hint)

    def test_hf_cache_lookup_supports_xdg_and_tilde(self) -> None:
        env_keys = (
            "HF_HUB_CACHE",
            "HUGGINGFACE_HUB_CACHE",
            "HF_HOME",
            "XDG_CACHE_HOME",
            "HOME",
        )
        base = {k: v for k, v in os.environ.items() if k not in env_keys}
        with tempfile.TemporaryDirectory() as tmp:
            for title, env, hub in (
                (
                    "XDG_CACHE_HOME",
                    {"HOME": f"{tmp}/h1", "XDG_CACHE_HOME": f"{tmp}/xdg"},
                    Path(f"{tmp}/xdg/huggingface/hub"),
                ),
                (
                    "HF_HOME with ~",
                    {"HOME": f"{tmp}/h2", "HF_HOME": "~/models"},
                    Path(f"{tmp}/h2/models/hub"),
                ),
            ):
                snap = (
                    hub / "models--Systran--faster-whisper-tiny" / "snapshots" / "abc"
                )
                snap.mkdir(parents=True)
                for fn in ("model.bin", "tokenizer.json", "config.json"):
                    (snap / fn).write_text("x", encoding="utf-8")
                refs = snap.parent.parent / "refs"
                refs.mkdir()
                (refs / "main").write_text("abc", encoding="utf-8")
                with mock.patch.dict(os.environ, {**base, **env}, clear=True):
                    found = eng_mod._resolve_whisper_snapshot("tiny")
                self.assertIsNotNone(found, f"Failed for {title}")

    def test_whisper_language_names_and_unknown_rejection(self) -> None:
        self.assertEqual(eng_mod._whisper_language_code("Japanese"), "ja")
        self.assertEqual(eng_mod._whisper_language_code("Korean"), "ko")
        self.assertEqual(eng_mod._whisper_language_code("Mandarin"), "zh")
        self.assertEqual(eng_mod._whisper_language_code("zh-CN"), "zh")
        self.assertEqual(eng_mod._whisper_language_code("Filipino"), "tl")

        # Valid language name ("Japanese") selects multilingual faster-whisper.
        factory = self._run_machine(
            apple_silicon=False,
            modules={"faster_whisper"},
            cached_repos={"Systran/faster-whisper-small"},
            ram_mb=16384,
            kwargs={"name": "faster-whisper", "language": "Japanese"},
        )
        self.assertIsInstance(factory, partial)

        # Unknown language must be refused at selection instead of crashing per request.
        with self.assertRaises(EngineError) as ctx:
            self._run_machine(
                apple_silicon=False,
                modules={"faster_whisper"},
                cached_repos={"Systran/faster-whisper-small"},
                ram_mb=16384,
                kwargs={"name": "faster-whisper", "language": "klingon"},
            )
        self.assertEqual(ctx.exception.code, "engine-unavailable")
        self.assertIn("not supported", ctx.exception.detail)

    def test_a_session_accepts_each_spelling_that_selection_accepts(self) -> None:
        """A name loaded a model of several GB, and then the session refused it."""
        for language, codes in {
            "English": {"en"}, "en_US": {"en"}, "Filipino": {"fil", "tl"}, "Mandarin": {"zh"}, "zh-CN": {"zh"},
        }.items():
            self.assertLessEqual(codes, eng_mod.language_codes(language), language)
        self.assertEqual(eng_mod.language_codes(None) | eng_mod.language_codes(" "), set())
        for name in (*eng_mod._WHISPER_NAME_TO_ISO, *eng_mod._NAME_TO_ISO, *eng_mod.WHISPER_LANGUAGES, *eng_mod.QWEN_LANGUAGES):
            codes = eng_mod.language_codes(name)
            self.assertIn(eng_mod._whisper_language_code(name), codes)
            self.assertIn(eng_mod._normalize_iso(name), codes)

    def test_selection_session_and_prompt_agree_on_each_language(self) -> None:
        """`Mandarin` was a language for the session, unknown to selection, and no name that the model knows."""
        qwen, whisper = "mlx-community/Qwen3-ASR-0.6B-8bit", "Systran/faster-whisper-small"
        names = {*eng_mod._WHISPER_NAME_TO_ISO, *eng_mod._NAME_TO_ISO, *eng_mod.WHISPER_LANGUAGES, *eng_mod.QWEN_LANGUAGES}
        spellings = {form for name in names for form in (name, name.title(), name.upper(), f" {name} ", f"{name}_XX")}
        accepted = set()
        for engine, repo, languages in (
            ("qwen-mlx", qwen, eng_mod.QWEN_LANGUAGES), ("faster-whisper", whisper, eng_mod.WHISPER_LANGUAGES),
        ):
            for language in (*spellings, "zh-yue", "zh-Hant-TW", "none", "auto", "klingon"):
                session = SimpleNamespace(_options=LiveOptions(language=language))
                heard = LiveSession._refusal(session, EngineInfo(engine, languages=languages)) is None
                with self.subTest(engine=engine, language=language):
                    try:
                        self._run_machine(
                            apple_silicon=True,
                            modules={"mlx_audio", "faster_whisper"},
                            cached_repos={repo},
                            ram_mb=16384,
                            kwargs={"name": engine, "language": language},
                        )
                    except EngineError as error:
                        self.assertIn("not supported", error.detail)
                        self.assertFalse(heard)
                        continue
                    self.assertTrue(heard)
                    if engine == "qwen-mlx":
                        accepted.add(language)
                        self.assertIn(eng_mod._normalize_iso(language), languages)
        self.assertLessEqual({"Mandarin", "Farsi", "English", "zh_XX", "zh-yue"}, accepted)

    def test_auto_keeps_the_best_engine_for_each_name_of_a_language(self) -> None:
        for language in ("zh", "Chinese", "Mandarin", "fa", "Persian", "Farsi"):
            factory = self._run_machine(
                apple_silicon=True,
                modules={"mlx_audio", "faster_whisper"},
                cached_repos={"mlx-community/Qwen3-ASR-1.7B-8bit", "Systran/faster-whisper-medium"},
                ram_mb=49152,
                kwargs={"language": language},
            )
            self.assertIs(factory.func, eng_mod._build_qwen_mlx, language)

    def test_importable_without_unix_resource_module(self) -> None:
        code = (
            "import sys; sys.modules['resource'] = None; "
            "import local_voice_runtime; "
            "statuses = local_voice_runtime.probe_engines(); "
            "assert [s.name for s in statuses] == ['qwen-mlx', 'faster-whisper', 'pocketsphinx']"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(Path(__file__).resolve().parent),
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)


class FasterWhisperAdapterUnitTests(unittest.TestCase):
    """Model-free unit tests for _FasterWhisperEngine prompt bounds, cancel, and output-limit."""

    def _make_stub_whisper(
        self,
        segments_fn: object,
        *,
        max_length: int = 448,
        timestamp_begin: int = 50363,
    ) -> eng_mod._FasterWhisperEngine:
        class _FakeTok:
            @staticmethod
            def encode(text: str) -> object:
                class _Enc:
                    # 1 token per 2 chars simulates dense BPE hotwords hitting the 223 cap.
                    ids = list(range(max(1, len(text) // 2)))

                return _Enc()

        class _FakeWhisper:
            hf_tokenizer = _FakeTok()

            def __init__(self) -> None:
                self.max_length = max_length
                self.last_kwargs: dict[str, object] = {}

            def transcribe(
                self, samples: object, **kwargs: object
            ) -> tuple[object, object]:
                self.last_kwargs = dict(kwargs)
                hotwords = kwargs.get("hotwords")
                hw_len = (
                    min(
                        max_length // 2 - 1,
                        len(self.hf_tokenizer.encode(" " + str(hotwords).strip()).ids),
                    )
                    if hotwords
                    else 0
                )
                prompt_len = (1 + hw_len if hotwords else 0) + 3
                max_new = kwargs.get("max_new_tokens")
                if isinstance(max_new, int) and prompt_len + max_new > self.max_length:
                    raise ValueError(
                        f"prompt {prompt_len} + max_new_tokens {max_new} > {self.max_length}"
                    )
                info = type("_Info", (), {"language": kwargs.get("language") or "en"})()
                return segments_fn(samples, kwargs), info  # type: ignore[operator]

        inst = object.__new__(eng_mod._FasterWhisperEngine)
        inst._np = _FakeNp()
        inst._language = None
        inst._model = _FakeWhisper()
        inst._timestamp_begin = timestamp_begin
        inst.info = EngineInfo(
            name="faster-whisper:stub",
            word_times=True,
            phrases=True,
            languages=eng_mod.WHISPER_LANGUAGES,
        )
        return inst

    def test_30s_and_20s_full_phrases_stay_within_whisper_448_limit(self) -> None:
        @dataclass
        class _Seg:
            text: str
            tokens: list[int]
            words: list[object]

        engine = self._make_stub_whisper(
            lambda _s, _k: [_Seg(" hello", [50363, 100, 50413], [])]
        )
        phrases = tuple(f"Kowalczyk{i:02d}xy" for i in range(60))
        for seconds, words in ((30.0, ()), (20.0, phrases), (30.0, phrases)):
            res = engine.run(
                RecognitionRequest(
                    pcm=_pcm_seconds(seconds),
                    start_sample=0,
                    final=True,
                    language="en",
                    phrases=words,
                )
            )
            self.assertEqual(res.text, "hello")

    def test_cancel_checked_between_transcribe_and_first_segment(self) -> None:
        iterated = False

        def _gen(_s: object, _k: object) -> object:
            nonlocal iterated
            iterated = True
            yield type(
                "_Seg", (), {"text": "never", "tokens": [50363, 10, 50400], "words": []}
            )()

        engine = self._make_stub_whisper(_gen)
        calls = 0

        def cancelled() -> bool:
            nonlocal calls
            calls += 1
            # First call (pre-transcribe) False; second call (post-transcribe) True.
            return calls >= 2

        res = engine.run(
            RecognitionRequest(
                pcm=_pcm_seconds(1.0), start_sample=0, final=True, cancelled=cancelled
            )
        )
        self.assertEqual(res.text, "")
        self.assertFalse(iterated)

    def test_cut_segment_at_token_limit_raises_output_limit(self) -> None:
        @dataclass
        class _Seg:
            text: str
            tokens: list[int]
            words: list[object]

        # Segment starting with timestamp_begin (50363) without closing timestamp indicates truncation.
        engine = self._make_stub_whisper(
            lambda _s, _k: [_Seg(" cut text", [50363, 100, 200, 300], [])]
        )
        with self.assertRaises(EngineError) as ctx:
            engine.run(
                RecognitionRequest(pcm=_pcm_seconds(2.0), start_sample=0, final=True)
            )
        self.assertEqual(ctx.exception.code, "engine-failed")
        self.assertEqual(ctx.exception.detail, "output-limit")

        # Reaching max_tokens directly also raises output-limit.
        engine2 = self._make_stub_whisper(
            lambda _s, k: [_Seg(" loop", [1] * int(k["max_new_tokens"]), [])]
        )
        with self.assertRaises(EngineError) as ctx2:
            engine2.run(
                RecognitionRequest(pcm=_pcm_seconds(1.0), start_sample=0, final=True)
            )
        self.assertEqual(ctx2.exception.detail, "output-limit")


@unittest.skipUnless(
    importlib.util.find_spec("mlx_audio") is not None
    and eng_mod._resolve_qwen_snapshot("mlx-community/Qwen3-ASR-0.6B-8bit") is not None,
    "mlx-audio and cached Qwen3-ASR-0.6B-8bit required",
)
class RealEngineSmokeTests(unittest.TestCase):
    def test_probe_and_select_on_this_host(self) -> None:
        statuses = {s.name: s for s in probe_engines()}
        self.assertTrue(statuses["qwen-mlx"].available)
        factory = select_engine("auto")
        self.assertIsInstance(factory, partial)
        restored = pickle.loads(pickle.dumps(factory))
        self.assertIsInstance(restored, partial)

    def test_the_installed_model_knows_each_language_code(self) -> None:
        from mlx_audio.stt.models.qwen3_asr.qwen3_asr import normalize_language

        snapshot = eng_mod._resolve_qwen_snapshot("mlx-community/Qwen3-ASR-0.6B-8bit")
        assert snapshot is not None
        known = json.loads((snapshot / "config.json").read_text(encoding="utf-8"))["support_languages"]
        self.assertEqual({normalize_language(code, known) for code in eng_mod.QWEN_LANGUAGES}, set(known))

    def test_qwen_06b_silence_and_memory_stats(self) -> None:
        prev = os.environ.get("HF_HUB_OFFLINE")
        os.environ["HF_HUB_OFFLINE"] = "1"
        try:
            engine = QwenMlxEngine("mlx-community/Qwen3-ASR-0.6B-8bit")
            try:
                res = engine.run(
                    RecognitionRequest(
                        pcm=_pcm_seconds(1.0), start_sample=0, final=True
                    )
                )
                self.assertEqual(res.text, "")
                stats = engine.memory_stats()
                self.assertGreater(stats["rss_mb"], 0)
                self.assertGreater(stats["mlx_peak_mb"], 0)
            finally:
                engine.close()
        finally:
            if prev is None:
                os.environ.pop("HF_HUB_OFFLINE", None)
            else:
                os.environ["HF_HUB_OFFLINE"] = prev


if __name__ == "__main__":
    unittest.main()
