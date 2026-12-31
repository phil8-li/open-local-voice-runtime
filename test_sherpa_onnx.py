"""Tests for local_voice_runtime/sherpa_onnx.py and sherpa-onnx selection in engines.py.

Runs under standard-library Python without sherpa_onnx or numpy installed by injecting
lightweight fake modules into sys.modules.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
import json
from pathlib import Path
import pickle
import struct
import subprocess
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest import mock

from local_voice import SAMPLE_RATE
from local_voice_runtime import engines as eng_mod
from local_voice_runtime import sherpa_onnx as sh_mod
from local_voice_runtime.contracts import EngineError, RecognitionRequest
from local_voice_runtime.engines import MODEL_MEMORY_MB, probe_engines, select_engine
from local_voice_runtime.sherpa_onnx import (
    SherpaOnnxEngine,
    inspect_sherpa_model_dir,
)


def _pcm_seconds(seconds: float) -> bytes:
    return b"\x00\x00" * int(seconds * SAMPLE_RATE)


class _FakeArray(list):
    def astype(self, _dtype: object) -> _FakeArray:
        return self

    def __truediv__(self, other: float) -> _FakeArray:
        return _FakeArray([x / other for x in self])


def _make_fake_np() -> ModuleType:
    mod = ModuleType("numpy")
    mod.float32 = "float32"  # type: ignore[attr-defined]

    def frombuffer(buf: bytes, dtype: str = "<i2") -> _FakeArray:
        count = len(buf) // 2
        return _FakeArray(list(struct.unpack(f"<{count}h", buf)))

    def zeros(n: int, dtype: object = None) -> _FakeArray:
        return _FakeArray([0.0] * int(n))

    mod.frombuffer = frombuffer  # type: ignore[attr-defined]
    mod.zeros = zeros  # type: ignore[attr-defined]
    return mod


@dataclass
class _FakeResult:
    text: str
    tokens: tuple[str, ...] = ()
    timestamps: tuple[float, ...] = ()
    lang: str = ""


class _FakeOnlineStream:
    def __init__(self, hotwords: str | None = None) -> None:
        self.hotwords = hotwords
        self.chunks: list[int] = []
        self.finished = False
        self.pending_steps = 0

    def accept_waveform(self, sample_rate: int, samples: _FakeArray) -> None:
        assert sample_rate == SAMPLE_RATE
        self.chunks.append(len(samples))
        if len(samples) > 0:
            self.pending_steps += 2

    def input_finished(self) -> None:
        self.finished = True
        self.pending_steps += 1


class _FakeOfflineStream:
    def __init__(self) -> None:
        self.samples_len = 0
        self.result = _FakeResult("")

    def accept_waveform(self, sample_rate: int, samples: _FakeArray) -> None:
        assert sample_rate == SAMPLE_RATE
        self.samples_len += len(samples)


def _make_fake_sherpa(*, transcript: str = "你好 world", lang: str = "<|zh|>", fail_decode: bool = False) -> tuple[ModuleType, dict[str, object]]:
    state: dict[str, object] = {
        "transducer_calls": [],
        "paraformer_online_calls": [],
        "sense_voice_calls": [],
        "paraformer_offline_calls": [],
        "streams": [],
        "decode_steps": 0,
    }

    class FakeOnlineRecognizer:
        def __init__(self, kind: str, kwargs: dict[str, object]) -> None:
            self.kind = kind
            self.kwargs = kwargs

        @classmethod
        def from_transducer(cls, **kwargs: object) -> FakeOnlineRecognizer:
            state["transducer_calls"].append(dict(kwargs))  # type: ignore[attr-defined]
            return cls("transducer", dict(kwargs))

        @classmethod
        def from_paraformer(cls, **kwargs: object) -> FakeOnlineRecognizer:
            state["paraformer_online_calls"].append(dict(kwargs))  # type: ignore[attr-defined]
            return cls("paraformer", dict(kwargs))

        def create_stream(self, hotwords: str | None = None) -> _FakeOnlineStream:
            s = _FakeOnlineStream(hotwords=hotwords)
            state["streams"].append(s)  # type: ignore[attr-defined]
            return s

        def is_ready(self, stream: _FakeOnlineStream) -> bool:
            return stream.pending_steps > 0

        def decode_stream(self, stream: _FakeOnlineStream) -> None:
            if fail_decode:
                raise RuntimeError("secret /private/model/path canarytext")
            stream.pending_steps = max(0, stream.pending_steps - 1)
            state["decode_steps"] = int(state["decode_steps"]) + 1  # type: ignore[arg-type]

        def get_result_all(self, stream: _FakeOnlineStream) -> _FakeResult:
            text = transcript
            if stream.hotwords:
                text = f"{transcript} [{stream.hotwords.splitlines()[0]}]"
            return _FakeResult(text=text, tokens=("你", "好", " world"), timestamps=(0.05, 0.15, 0.30))

        def get_result(self, stream: _FakeOnlineStream) -> str:
            return self.get_result_all(stream).text

    class FakeOfflineRecognizer:
        def __init__(self, kind: str, kwargs: dict[str, object]) -> None:
            self.kind = kind
            self.kwargs = kwargs

        @classmethod
        def from_sense_voice(cls, **kwargs: object) -> FakeOfflineRecognizer:
            state["sense_voice_calls"].append(dict(kwargs))  # type: ignore[attr-defined]
            return cls("sense-voice", dict(kwargs))

        @classmethod
        def from_paraformer(cls, **kwargs: object) -> FakeOfflineRecognizer:
            state["paraformer_offline_calls"].append(dict(kwargs))  # type: ignore[attr-defined]
            return cls("offline-paraformer", dict(kwargs))

        def create_stream(self) -> _FakeOfflineStream:
            s = _FakeOfflineStream()
            state["streams"].append(s)  # type: ignore[attr-defined]
            return s

        def decode_stream(self, stream: _FakeOfflineStream) -> None:
            if fail_decode:
                raise RuntimeError("secret /private/model/path canarytext")
            stream.result = _FakeResult(text=transcript, lang=lang)

    mod = ModuleType("sherpa_onnx")
    mod.OnlineRecognizer = FakeOnlineRecognizer  # type: ignore[attr-defined]
    mod.OfflineRecognizer = FakeOfflineRecognizer  # type: ignore[attr-defined]
    return mod, state


def _populate_zipformer_dir(folder: Path, *, with_fp32: bool = True, with_bpe: bool = True) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    letters = "\n".join(f"{chr(c)} {i}" for i, c in enumerate(range(ord("A"), ord("Z") + 1), start=3))
    (folder / "tokens.txt").write_text(f"<blk> 0\n你 1\n好 2\n{letters}\n测 30\n试 31\n", encoding="utf-8")
    (folder / "encoder-epoch-99-avg-1.int8.onnx").write_bytes(b"int8-enc")
    (folder / "decoder-epoch-99-avg-1.int8.onnx").write_bytes(b"int8-dec")
    (folder / "joiner-epoch-99-avg-1.int8.onnx").write_bytes(b"int8-joi")
    if with_fp32:
        (folder / "encoder-epoch-99-avg-1.onnx").write_bytes(b"fp32-enc")
        (folder / "decoder-epoch-99-avg-1.onnx").write_bytes(b"fp32-dec")
        (folder / "joiner-epoch-99-avg-1.onnx").write_bytes(b"fp32-joi")
    if with_bpe:
        bpe_lines = "\n".join(f"{chr(c)}\t-1.0" for c in range(ord("A"), ord("Z") + 1))
        (folder / "bpe.vocab").write_text(f"<blk>\t0.0\n{bpe_lines}\n", encoding="utf-8")


def _populate_sense_voice_dir(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "tokens.txt").write_text("<unk> 0\n<|zh|> 1\n<|en|> 2\n<|nospeech|> 3\n", encoding="utf-8")
    (folder / "model.int8.onnx").write_bytes(b"int8-sv")
    (folder / "model.onnx").write_bytes(b"fp32-sv")


def _populate_streaming_paraformer_dir(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "tokens.txt").write_text("<blk> 0\n你 1\n", encoding="utf-8")
    (folder / "encoder.int8.onnx").write_bytes(b"int8-enc")
    (folder / "decoder.int8.onnx").write_bytes(b"int8-dec")


def _populate_offline_paraformer_dir(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "tokens.txt").write_text("<blk> 0\n你 1\n", encoding="utf-8")
    (folder / "model.int8.onnx").write_bytes(b"int8-pf")


class SherpaOnnxInspectionAndImportTests(unittest.TestCase):
    def test_import_has_zero_third_party_imports(self) -> None:
        code = (
            "import sys; "
            "import local_voice_runtime.sherpa_onnx; "
            "assert 'sherpa_onnx' not in sys.modules; "
            "assert 'numpy' not in sys.modules"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(Path(__file__).resolve().parent),
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_inspect_model_dirs_prefers_int8_and_detects_all_four_kinds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            zf = root / "zipformer"
            _populate_zipformer_dir(zf)
            meta_zf = inspect_sherpa_model_dir(zf)
            self.assertIsNotNone(meta_zf)
            assert meta_zf is not None
            self.assertEqual(meta_zf["kind"], "streaming-transducer")
            self.assertTrue(meta_zf["encoder"].name.endswith(".int8.onnx"))
            self.assertTrue(meta_zf["streaming"])
            self.assertTrue(meta_zf["phrases"])
            self.assertIsNotNone(meta_zf["bpe_vocab"])

            # Renamed hash folder still detects SenseVoice via tokens.txt markers!
            sv = root / "deadbeef01234567"
            _populate_sense_voice_dir(sv)
            meta_sv = inspect_sherpa_model_dir(sv)
            self.assertIsNotNone(meta_sv)
            assert meta_sv is not None
            self.assertEqual(meta_sv["kind"], "sense-voice")
            self.assertTrue(meta_sv["model"].name.endswith(".int8.onnx"))
            self.assertFalse(meta_sv["streaming"])
            self.assertFalse(meta_sv["phrases"])
            self.assertIn("yue", meta_sv["languages"])

            spf = root / "stream_pf"
            _populate_streaming_paraformer_dir(spf)
            meta_spf = inspect_sherpa_model_dir(spf)
            self.assertIsNotNone(meta_spf)
            assert meta_spf is not None
            self.assertEqual(meta_spf["kind"], "streaming-paraformer")
            self.assertTrue(meta_spf["streaming"])
            self.assertFalse(meta_spf["phrases"])

            opf = root / "offline_pf"
            _populate_offline_paraformer_dir(opf)
            meta_opf = inspect_sherpa_model_dir(opf)
            self.assertIsNotNone(meta_opf)
            assert meta_opf is not None
            self.assertEqual(meta_opf["kind"], "offline-paraformer")
            self.assertFalse(meta_opf["streaming"])

            empty = root / "incomplete"
            empty.mkdir()
            (empty / "tokens.txt").write_text("x 0\n", encoding="utf-8")
            self.assertIsNone(inspect_sherpa_model_dir(empty))


class SherpaOnnxAdapterTests(unittest.TestCase):
    def test_streaming_zipformer_clip_incremental_and_hotwords(self) -> None:
        fake_np = _make_fake_np()
        fake_sh, state = _make_fake_sherpa(transcript="你好 world")

        with tempfile.TemporaryDirectory() as tmp:
            zf = Path(tmp) / "sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20"
            _populate_zipformer_dir(zf)
            with mock.patch.dict(sys.modules, {"numpy": fake_np, "sherpa_onnx": fake_sh}):
                engine = SherpaOnnxEngine(zf)
                self.assertTrue(engine.streaming)
                self.assertTrue(engine.info.phrases)
                self.assertEqual(len(state["transducer_calls"]), 1)  # type: ignore[arg-type]
                self.assertEqual(state["transducer_calls"][0]["decoding_method"], "greedy_search")  # type: ignore[index]

                # Clip decode without phrases uses greedy_search.
                res = engine.run(RecognitionRequest(pcm=_pcm_seconds(0.5), start_sample=0, final=True))
                self.assertEqual(res.text, "你好 world")
                self.assertEqual(len(res.words), 3)

                # Incremental decode with phrases lazily creates modified_beam_search + bpe_vocab!
                dec = engine.open(RecognitionRequest(pcm=b"", start_sample=0, phrases=("AlphaCluster", "DeltaProto")))
                p1 = dec.push(_pcm_seconds(0.25))
                self.assertIn("AlphaCluster", p1.text)
                p2 = dec.push(_pcm_seconds(0.25))
                self.assertIn("AlphaCluster", p2.text)
                fin = dec.finish()
                self.assertIn("AlphaCluster", fin.text)
                dec.close()

                self.assertEqual(len(state["transducer_calls"]), 2)  # type: ignore[arg-type]
                hw_cfg = state["transducer_calls"][1]  # type: ignore[index]
                self.assertEqual(hw_cfg["decoding_method"], "modified_beam_search")
                self.assertEqual(hw_cfg["modeling_unit"], "cjkchar+bpe")
                self.assertEqual(state["streams"][-1].hotwords, "AlphaCluster\nDeltaProto")  # type: ignore[index]
                self.assertTrue(state["streams"][-1].finished)  # type: ignore[index]

                # Closed decoder raises engine-failed.
                with self.assertRaises(EngineError) as closed_ctx:
                    dec.push(_pcm_seconds(0.1))
                self.assertEqual(closed_ctx.exception.code, "engine-failed")

                # Odd PCM raises invalid-audio.
                with self.assertRaises(EngineError) as odd_ctx:
                    engine.run(RecognitionRequest(pcm=b"\x00\x01\x02", start_sample=0))
                self.assertEqual(odd_ctx.exception.code, "invalid-audio")

                # Phrase limits enforced.
                with self.assertRaises(ValueError):
                    engine.run(
                        RecognitionRequest(
                            pcm=_pcm_seconds(0.2),
                            start_sample=0,
                            phrases=tuple(f"p{i}" for i in range(65)),
                        )
                    )

                engine.close()
                with self.assertRaises(EngineError) as eng_closed:
                    engine.run(RecognitionRequest(pcm=_pcm_seconds(0.2), start_sample=0))
                self.assertEqual(eng_closed.exception.code, "engine-failed")

    def test_hotword_filter_strips_syntax_and_oov_and_prebuilt_hotwords_loads_once(self) -> None:
        fake_np = _make_fake_np()
        fake_sh, state = _make_fake_sherpa(transcript="ok")

        with tempfile.TemporaryDirectory() as tmp:
            zf = Path(tmp) / "zf_hw"
            _populate_zipformer_dir(zf)
            with mock.patch.dict(sys.modules, {"numpy": fake_np, "sherpa_onnx": fake_sh}):
                # use_hotwords=True builds ONLY one modified_beam_search recognizer at startup.
                engine = SherpaOnnxEngine(zf, use_hotwords=True)
                self.assertEqual(len(state["transducer_calls"]), 1)  # type: ignore[arg-type]
                self.assertEqual(state["transducer_calls"][0]["decoding_method"], "modified_beam_search")  # type: ignore[index]

                tricky = (
                    "C #1",
                    "team #launch",
                    "note :fast",
                    "@handle",
                    "a/b",
                    "émigré Zoë",
                    "こんにちは",
                    "🚀",
                    "don't",
                    "123",
                    "AlphaCluster",
                    "测试",
                )
                dec = engine.open(RecognitionRequest(pcm=b"", start_sample=0, phrases=tricky))
                dec.close()
                # Still only 1 recognizer built, and ONLY safe in-vocab phrases passed!
                self.assertEqual(len(state["transducer_calls"]), 1)  # type: ignore[arg-type]
                self.assertEqual(state["streams"][-1].hotwords, "AlphaCluster\n测试")  # type: ignore[index]

                # When ALL phrases are unsafe/OOV, hotwords is None (does not fail or pass garbage).
                dec2 = engine.open(RecognitionRequest(pcm=b"", start_sample=0, phrases=("C #1", "🚀", "émigré")))
                dec2.close()
                self.assertIsNone(state["streams"][-1].hotwords)  # type: ignore[index]
                engine.close()

    def test_missing_numpy_gives_numpy_hint(self) -> None:
        fake_sh, _ = _make_fake_sherpa()
        with mock.patch.dict(sys.modules, {"sherpa_onnx": fake_sh, "numpy": None}):
            with self.assertRaises(EngineError) as ctx:
                SherpaOnnxEngine("sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20")
            self.assertEqual(ctx.exception.detail, "numpy-missing")
            self.assertIn("numpy", ctx.exception.hint)

    def test_streaming_paraformer_and_sense_voice_clip(self) -> None:
        fake_np = _make_fake_np()
        fake_sh, state = _make_fake_sherpa(transcript="今天天气很好", lang="<|zh|>")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sv = root / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
            _populate_sense_voice_dir(sv)
            spf = root / "sherpa-onnx-streaming-paraformer-bilingual-zh-en"
            _populate_streaming_paraformer_dir(spf)

            with mock.patch.dict(sys.modules, {"numpy": fake_np, "sherpa_onnx": fake_sh}):
                sv_eng = SherpaOnnxEngine(sv)
                self.assertFalse(sv_eng.streaming)
                self.assertFalse(sv_eng.info.phrases)
                res = sv_eng.run(RecognitionRequest(pcm=_pcm_seconds(0.5), start_sample=0, final=True))
                self.assertEqual(res.text, "今天天气很好")
                self.assertEqual(res.language, "zh")

                with self.assertRaises(EngineError) as not_stream:
                    sv_eng.open(RecognitionRequest(pcm=b"", start_sample=0))
                self.assertEqual(not_stream.exception.code, "engine-unavailable")
                sv_eng.close()

                spf_eng = SherpaOnnxEngine(spf)
                self.assertTrue(spf_eng.streaming)
                dec = spf_eng.open(RecognitionRequest(pcm=_pcm_seconds(0.2), start_sample=0))
                fin = dec.finish()
                self.assertEqual(fin.text, "今天天气很好")
                dec.close()
                spf_eng.close()

    def test_cancellation_stops_decode_early(self) -> None:
        fake_np = _make_fake_np()
        fake_sh, state = _make_fake_sherpa(transcript="never")

        with tempfile.TemporaryDirectory() as tmp:
            zf = Path(tmp) / "zf"
            _populate_zipformer_dir(zf)
            with mock.patch.dict(sys.modules, {"numpy": fake_np, "sherpa_onnx": fake_sh}):
                engine = SherpaOnnxEngine(zf)
                checks = 0

                def cancelled() -> bool:
                    nonlocal checks
                    checks += 1
                    return checks >= 3

                dec = engine.open(RecognitionRequest(pcm=b"", start_sample=0, cancelled=cancelled))
                res = dec.push(_pcm_seconds(0.5))
                self.assertEqual(res.text, "")
                self.assertLessEqual(int(state["decode_steps"]), 1)  # type: ignore[arg-type]
                dec.close()
                engine.close()

    def test_missing_model_and_runtime_errors_never_leak_paths_or_text(self) -> None:
        fake_np = _make_fake_np()
        fake_sh, _ = _make_fake_sherpa(fail_decode=True)

        with mock.patch.dict(sys.modules, {"numpy": fake_np, "sherpa_onnx": fake_sh}):
            # Absolute and relative unknown model paths must never appear in error or hint.
            for secret_model in ("/private/secret_user_dir/missing_model", "secret_rel_dir/missing_model"):
                with self.assertRaises(EngineError) as miss:
                    SherpaOnnxEngine(secret_model)
                self.assertEqual(miss.exception.code, "engine-unavailable")
                self.assertNotIn("secret", str(miss.exception))
                self.assertNotIn("secret", miss.exception.hint)

            with tempfile.TemporaryDirectory() as tmp:
                # Local directory basename must never leak into engine.info.name.
                sv = Path(tmp) / "secret_local_folder"
                _populate_sense_voice_dir(sv)
                engine = SherpaOnnxEngine(sv)
                self.assertEqual(engine.info.name, "sherpa-onnx:sense-voice")
                self.assertNotIn("secret_local_folder", engine.info.name)

                # Arbitrary language string must never leak into EngineError.
                with self.assertRaises(EngineError) as lang_err:
                    engine.run(RecognitionRequest(pcm=_pcm_seconds(0.2), start_sample=0, language="secret_lang_canary"))
                self.assertEqual(lang_err.exception.detail, "language-not-supported")
                self.assertNotIn("secret_lang_canary", str(lang_err.exception))

                with self.assertRaises(EngineError) as fail:
                    engine.run(RecognitionRequest(pcm=_pcm_seconds(0.5), start_sample=0))
                self.assertEqual(fail.exception.code, "engine-failed")
                self.assertNotIn("canarytext", str(fail.exception))
                self.assertNotIn("/private/model/path", str(fail.exception))
                engine.close()

                # Direct accept_waveform / input_finished exceptions must be sanitized too.
                zf = Path(tmp) / "secret_zf_dir"
                _populate_zipformer_dir(zf)
                zf_eng = SherpaOnnxEngine(zf)
                self.assertEqual(zf_eng.info.name, "sherpa-onnx:streaming-transducer")
                dec = zf_eng.open(RecognitionRequest(pcm=b"", start_sample=0))

                def _boom(*_a, **_kw):
                    raise RuntimeError("secret /private/audio/path canarytext")

                dec._stream.accept_waveform = _boom  # type: ignore[union-attr]
                with self.assertRaises(EngineError) as push_err:
                    dec.push(_pcm_seconds(0.1))
                self.assertEqual(push_err.exception.code, "engine-failed")
                self.assertNotIn("canarytext", str(push_err.exception))
                self.assertNotIn("/private/audio/path", str(push_err.exception))

                with self.assertRaises(EngineError) as fin_err:
                    dec.finish()
                self.assertEqual(fin_err.exception.code, "engine-failed")
                self.assertNotIn("canarytext", str(fin_err.exception))
                dec.close()
                zf_eng.close()


class SherpaSelectionTests(unittest.TestCase):
    def test_probe_select_and_auto_fallback_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            zf = root / "sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20"
            sv = root / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
            _populate_zipformer_dir(zf)
            _populate_sense_voice_dir(sv)

            # All sherpa entries in MODEL_MEMORY_MB must be <= 800 MB.
            for model_id in eng_mod.SHERPA_MODELS:
                self.assertIn(model_id, MODEL_MEMORY_MB)
                self.assertLessEqual(MODEL_MEMORY_MB[model_id], 800)

            def fake_resolve(model: str) -> Path | None:
                if "zipformer" in model:
                    return zf
                if "sense-voice" in model:
                    return sv
                return None

            with (
                mock.patch.object(eng_mod, "_is_apple_silicon", return_value=False),
                mock.patch.object(eng_mod, "_has_module", side_effect=lambda m: m in ("sherpa_onnx", "numpy")),
                mock.patch.object(eng_mod, "_resolve_sherpa_snapshot", side_effect=fake_resolve),
                mock.patch.object(eng_mod, "_physical_memory_mb", return_value=4096),
            ):
                # Default probe_engines() stays compatible; include_optional=True includes sherpa-onnx.
                default_names = [s.name for s in probe_engines()]
                self.assertEqual(default_names, ["qwen-mlx", "faster-whisper", "pocketsphinx"])
                all_statuses = probe_engines(include_optional=True)
                self.assertEqual(
                    [s.name for s in all_statuses],
                    ["qwen-mlx", "faster-whisper", "sherpa-onnx", "pocketsphinx"],
                )
                sh_status = all_statuses[2]
                self.assertTrue(sh_status.available)
                self.assertEqual(sh_status.memory_mb, 550)

                # Explicit select_engine("sherpa-onnx") returns picklable factory.
                fac = select_engine("sherpa-onnx", phrases=True)
                self.assertIsInstance(fac, partial)
                restored = pickle.loads(pickle.dumps(fac))
                self.assertEqual(restored.func.__name__, "_build_sherpa")

                # Auto fallback picks sherpa-onnx when qwen & whisper unavailable.
                auto_fac = select_engine("auto", language="zh")
                self.assertEqual(auto_fac.func.__name__, "_build_sherpa")

                # Budget too small (300 MB < 450 MB) rejects sherpa-onnx cleanly.
                with self.assertRaises(EngineError) as small_mem:
                    select_engine("sherpa-onnx", memory_mb=300)
                self.assertEqual(small_mem.exception.code, "engine-unavailable")
                self.assertIn("increase memory_mb", small_mem.exception.hint)

                # Language "ja" selects SenseVoice (since Zipformer is zh/en only).
                ja_fac = select_engine("sherpa-onnx", language="ja")
                self.assertIn("sense-voice", ja_fac.args[0])

                # Unsupported language rejected cleanly without echoing input.
                with self.assertRaises(EngineError) as bad_lang:
                    select_engine("sherpa-onnx", language="secret_klingon_canary")
                self.assertEqual(bad_lang.exception.code, "engine-unavailable")
                self.assertEqual(bad_lang.exception.detail, "language-not-supported")
                self.assertNotIn("secret_klingon_canary", str(bad_lang.exception))

                # Unknown relative model path never leaks into select_engine hint.
                with self.assertRaises(EngineError) as bad_rel:
                    select_engine("sherpa-onnx", model="secret_rel_folder/model")
                self.assertNotIn("secret_rel_folder", bad_rel.exception.hint)

                # Phrases on SenseVoice only fails cleanly.
                with self.assertRaises(EngineError) as no_phrases:
                    select_engine("sherpa-onnx", model=str(sv), phrases=True)
                self.assertEqual(no_phrases.exception.code, "engine-unavailable")
                self.assertIn("phrases", no_phrases.exception.detail)


if __name__ == "__main__":
    unittest.main()
