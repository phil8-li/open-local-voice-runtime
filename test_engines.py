"""Tests for engine probing, selection, SegmentEngine, and QwenMlxEngine."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
import importlib.util
import os
from pathlib import Path
import pickle
import struct
import time
import unittest
from unittest import mock

from local_voice import SAMPLE_RATE, TimedWord
from local_voice_runtime.contracts import (
    EngineError,
    EngineInfo,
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
        self.peak_bytes = 512 * 1024 * 1024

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

    def get_peak_memory(self) -> int:
        return self.peak_bytes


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
    language: str | None = None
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
        # 1.0 s audio -> limit = 32 + 14 * 1 = 46 tokens; stream 60 non-EOS tokens.
        vocab = {1: "a"}
        fake = _FakeFastQwenModel([1] * 60, vocab, eos=0)
        engine, _ = self._make_engine(fake)

        with self.assertRaises(EngineError) as ctx:
            engine.run(
                RecognitionRequest(pcm=_pcm_seconds(1.0), start_sample=0, final=True)
            )
        self.assertEqual(ctx.exception.code, "engine-failed")
        self.assertEqual(ctx.exception.detail, "output-limit")

    def test_phrases_limits(self) -> None:
        self.assertEqual(validate_phrases(("alpha", " beta ")), "alpha, beta")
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
        fake = _FakeFallbackQwenModel(
            _FakeGenerateOutput(
                text="language Chinese<asr_text>测试", generation_tokens=4
            )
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

        # Output limit also caught on fallback path.
        loop_fake = _FakeFallbackQwenModel(
            _FakeGenerateOutput(text="loop", generation_tokens=999)
        )
        loop_engine, _ = self._make_engine(loop_fake)
        with self.assertRaises(EngineError) as ctx:
            loop_engine.run(RecognitionRequest(pcm=_pcm_seconds(1.0), start_sample=0))
        self.assertEqual(ctx.exception.detail, "output-limit")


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
            # 2. Apple Silicon 8 GB (budget 2048 MB) -> Qwen 1.7B too big, picks Qwen 0.6B
            (
                "m02_mac_8gb_qwen_06b",
                dict(
                    apple_silicon=True,
                    modules={"mlx_audio"},
                    cached_repos={q17, q06},
                    ram_mb=8192,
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
        """Package is not registered on PyPI: shipped files must use direct git+https URLs."""
        import re

        bare_re = re.compile(
            r"""pip\s+install\s+(?:-[^\s]+\s+)*["']?open-local-voice-runtime(?:\[[^\]]+\])?(?!\s*@\s*git\+)(?:["']|\s|$)"""
        )
        repo_root = Path(__file__).resolve().parent
        skip_dirs = {".git", "node_modules", "__pycache__", ".venv", "dist"}
        offenders: list[str] = []
        for path in repo_root.rglob("*"):
            if any(part in skip_dirs for part in path.parts):
                continue
            if path.suffix not in (".py", ".md") or not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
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
