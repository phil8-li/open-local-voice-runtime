"""Tests for bench_live.py: normalizer, script mismatch, exact latency percentiles, and privacy."""

from __future__ import annotations

import json
import math
from pathlib import Path
import random
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import wave

import bench_live
from bench_live import (
    NORMALIZER,
    ContinuousVad,
    _format_human,
    _last_voiced_sample,
    _score_tokens,
    _tokenize_normalized,
    count_script_mismatch,
    normalize_eval_text,
    run_live_manifest,
    summarize_samples,
)
from local_voice import SAMPLE_RATE
from local_voice_runtime.contracts import (
    Commit,
    End,
    EngineInfo,
    LiveOptions,
    Partial,
    Problem,
    Recognition,
)


def _write_tone_wav(path: Path, seconds: float = 1.0, amp: int = 8000) -> None:
    count = int(seconds * SAMPLE_RATE)
    samples = [
        int(amp * math.sin(2.0 * math.pi * 300.0 * i / SAMPLE_RATE))
        for i in range(count)
    ]
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(SAMPLE_RATE)
        wav_file.writeframes(struct.pack(f"<{count}h", *samples))


class _ManualClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


class NormalizerAndScriptTests(unittest.TestCase):
    def test_english_numbers_percent_currency(self) -> None:
        self.assertEqual(NORMALIZER, "1")
        self.assertEqual(normalize_eval_text("twenty-one", "en"), "21")
        self.assertEqual(normalize_eval_text("two hundred and fifty", "en"), "250")
        self.assertEqual(normalize_eval_text("fifty percent", "en"), "50%")
        self.assertEqual(
            normalize_eval_text("three dollars and fifty cents", "en"), "$3.50"
        )
        self.assertEqual(normalize_eval_text("twenty euros", "en"), "€20")

    def test_a_number_word_before_a_full_stop_is_a_number(self) -> None:
        self.assertEqual(normalize_eval_text("at nine. Bring twenty-one.", "en"), "at 9. Bring 21.")
        self.assertEqual(normalize_eval_text("version 3.5. Then U.S. dates", "en"), "version 3.5. Then U.S. dates")
        self.assertEqual(
            _tokenize_normalized("It starts at nine. Bring it.", "en"),
            _tokenize_normalized("it starts at 9 bring it", "en"),
        )

    def test_chinese_numbers_percent_currency(self) -> None:
        self.assertEqual(normalize_eval_text("二十", "zh"), "20")
        # A Chinese number beside a Latin word stays a token of its own, or a comma changes the score.
        self.assertEqual(_tokenize_normalized("一个是tea一个是ice二十cup", "mixed"),
                         _tokenize_normalized("一个是 tea，一个是 ice, 20 cup。", "mixed"))
        self.assertEqual(normalize_eval_text("一百二十三", "zh"), "123")
        self.assertEqual(normalize_eval_text("百分之五十", "zh"), "50%")
        self.assertEqual(normalize_eval_text("五十元", "zh"), "¥50")
        self.assertEqual(normalize_eval_text("三点五", "zh"), "3.5")
        self.assertEqual(normalize_eval_text("二零二四年", "zh"), "2024年")

    def test_no_script_conversion_reports_mismatch(self) -> None:
        ref = "我们今天学习语言"
        hyp = "我們今天學習語言"
        self.assertEqual(normalize_eval_text(hyp, "zh"), hyp)
        mismatch = count_script_mismatch(ref, hyp)
        self.assertEqual(mismatch["mismatched_chars"], 4)
        self.assertEqual(mismatch["opposite_script"], 1)

    def test_wrong_numbers_stay_errors_and_equivalent_formats_match(self) -> None:
        def rate(lang: str, ref: str, hyp: str) -> float:
            return _score_tokens(
                _tokenize_normalized(ref, lang), _tokenize_normalized(hyp, lang)
            ).rate

        # Wrong transcripts must never collapse to 0 error rate.
        wrong_pairs = (
            ("en", "one two three", "six"),
            ("en", "one two three four", "ten"),
            ("en", "two and three apples", "five apples"),
            ("en", "call five five five", "call fifteen"),
            ("zh", "百分之五十", "五十"),
            ("zh", "三点五", "三十五"),
            ("zh", "二十一二岁", "二十二岁"),
        )
        for lang, ref, hyp in wrong_pairs:
            with self.subTest(kind="wrong", lang=lang, ref=ref, hyp=hyp):
                self.assertGreater(rate(lang, ref, hyp), 0.0)

        # Equivalent numbers in different formats must score 0.0.
        same_pairs = (
            ("en", "nineteen ninety nine", "1999"),
            ("en", "twenty twenty four", "2024"),
            ("en", "twenty oh five", "2005"),
            ("en", "one hundred and five", "105"),
            ("zh", "一万五", "15000"),
            ("zh", "两百五", "250"),
            ("zh", "三点二十分", "3点20分"),
            ("zh", "零零七", "007"),
            ("zh", "一千零五十", "1050"),
        )
        for lang, ref, hyp in same_pairs:
            with self.subTest(kind="same", lang=lang, ref=ref, hyp=hyp):
                self.assertEqual(rate(lang, ref, hyp), 0.0)

        # Swapped digits in 4-digit spoken sequences must never score 0.0.
        rng = random.Random(7)
        digits = "one two three four five six seven eight nine".split()
        for _ in range(100):
            seq = [rng.choice(digits) for _ in range(4)]
            swapped = seq[:]
            i, j = rng.sample(range(4), 2)
            swapped[i], swapped[j] = swapped[j], swapped[i]
            if seq != swapped:
                self.assertGreater(rate("en", " ".join(seq), " ".join(swapped)), 0.0)


class BenchLiveFakeSessionTests(unittest.TestCase):
    def test_known_delays_give_exact_percentiles_and_zero_leaks(self) -> None:
        """25 utterances with deterministic delays verify exact median/p95/max and zero privacy leaks."""
        n_clips = 25
        # Deterministic known delays in milliseconds for each utterance i = 0..24:
        # first_partial = 200 + 20 * i -> [200, 220, ..., 680]
        # endpoint_to_final = 10 + 10 * i -> [10, 20, ..., 250]
        expected_fp = [200.0 + 20.0 * i for i in range(n_clips)]
        expected_ef = [10.0 + 10.0 * i for i in range(n_clips)]
        options = LiveOptions(pre_roll_ms=200, speculate_ms=160, endpoint_ms=500)

        canary_ref = "canaryalpha"
        canary_hyp = "canarybeta"
        canary_file = "secretclipname"

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_rows = []
            for i in range(n_clips):
                wav_name = f"{canary_file}_{i:02d}.wav"
                _write_tone_wav(root / wav_name, seconds=1.0)
                manifest_rows.append(
                    {
                        "language": "en",
                        "device": "test-cpu",
                        "noise": "quiet",
                        "model": "fake-engine",
                        "wav": wav_name,
                        "reference": f"{canary_ref} twenty one dollars",
                        "sample_origin": "synthetic",
                        "numbers": ["21"],
                        "currency": ["$21"],
                        "negation": ["not"],
                        "names": ["Ada"],
                        "acronyms": ["API"],
                        "dates": ["2026"],
                    }
                )
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps(manifest_rows), encoding="utf-8")

            clock = _ManualClock()

            class FakeSession:
                def __init__(
                    self,
                    _engine: object,
                    *,
                    vad: object = None,
                    options: LiveOptions,
                    recording_id: str,
                    on_event: object,
                ) -> None:
                    self._opts = options
                    self._on_event = on_event
                    self._samples = 0
                    self._emitted = 0

                def feed(self, pcm: bytes, *, timeout: float | None = 0) -> bool:
                    self._samples += len(pcm) // 2
                    return True

                def finish(self) -> None:
                    # Each clip is 1.0 s + 1.0 s gap = 2.0 s = 32000 samples.
                    pre_roll = round(self._opts.pre_roll_ms * SAMPLE_RATE / 1000)
                    tail_s = (self._opts.endpoint_ms - self._opts.speculate_ms) / 1000.0
                    for i in range(n_clips):
                        start = i * 2 * SAMPLE_RATE
                        end = start + SAMPLE_RATE  # 1.0 s clip
                        onset_s = (start + pre_roll) / SAMPLE_RATE
                        endpoint_s = end / SAMPLE_RATE + tail_s

                        # Emit an early wrong-first-token partial that must be ignored.
                        clock.t = onset_s + 0.05
                        self._on_event(Partial(start, end, i, 1, "", "wrongfirst"))

                        # Emit the first valid partial at the exact known latency.
                        clock.t = onset_s + expected_fp[i] / 1000.0
                        self._on_event(
                            Partial(
                                start, end, i, 2, canary_hyp, " $21 not Ada API 2026"
                            )
                        )

                        # Emit final commit at exact known endpoint_to_final latency.
                        clock.t = endpoint_s + expected_ef[i] / 1000.0
                        revised = i < 2  # 2 of 25 revised -> 0.08
                        self._on_event(
                            Commit(
                                start,
                                end,
                                i,
                                "speech",
                                revision=3,
                                text=f"{canary_hyp} $21 not Ada API 2026",
                                forced=False,
                                revised=revised,
                            )
                        )
                    self._on_event(End("completed", self._samples, n_clips, 0))

            report = run_live_manifest(
                manifest_path,
                options=options,
                pace=0,
                session_cls=FakeSession,
                clock=clock,
            )

            self.assertEqual(report["clock_mode"], "virtual")
            self.assertEqual(report["normalizer"], "1")
            self.assertEqual(report["tokenizer_version"], 2)
            self.assertEqual(len(report["groups"]), 1)
            grp = report["groups"][0]

            self.assertEqual(grp["clips"], n_clips)
            self.assertEqual(grp["utterances"], n_clips)
            self.assertEqual(
                grp["latency_ms"]["first_partial"], summarize_samples(expected_fp)
            )
            self.assertEqual(
                grp["latency_ms"]["endpoint_to_final"], summarize_samples(expected_ef)
            )
            # Check exact numbers: median of [200..680] is 440, p95 (ceil(0.95*25)=24 -> idx 23) is 660.
            self.assertEqual(grp["latency_ms"]["first_partial"]["median"], 440.0)
            self.assertEqual(grp["latency_ms"]["first_partial"]["p95"], 660.0)
            self.assertEqual(grp["latency_ms"]["first_partial"]["max"], 680.0)
            # Endpoint->final: median 130, p95 (idx 23) 240, max 250.
            self.assertEqual(grp["latency_ms"]["endpoint_to_final"]["median"], 130.0)
            self.assertEqual(grp["latency_ms"]["endpoint_to_final"]["p95"], 240.0)
            self.assertEqual(grp["latency_ms"]["endpoint_to_final"]["max"], 250.0)

            # Stability: 2 / 25 = 0.08
            self.assertEqual(grp["stable_words_wrong"]["revised_utterances"], 2)
            self.assertEqual(grp["stable_words_wrong"]["stable_utterances"], 25)
            self.assertAlmostEqual(grp["stable_words_wrong"]["rate"], 0.08, places=6)

            # Entity recall present for all labeled categories.
            recall = grp["entity_recall"]
            self.assertEqual(recall["currency"]["recall"], 1.0)
            self.assertEqual(recall["negation"]["recall"], 1.0)
            self.assertEqual(recall["names"]["recall"], 1.0)
            self.assertEqual(recall["acronyms"]["recall"], 1.0)
            self.assertEqual(recall["dates"]["recall"], 1.0)

            # Privacy: zero manifest references, hypotheses, or file names in JSON or text output.
            serialized = json.dumps(report)
            human = _format_human(report)
            for forbidden in (
                canary_ref,
                canary_hyp,
                canary_file,
                "Ada",
                "API",
                "twenty",
            ):
                self.assertNotIn(forbidden, serialized)
                self.assertNotIn(forbidden, human)

    def test_raw_vs_normalized_format_error_delta_in_mandarin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_tone_wav(root / "zh.wav", seconds=1.0)
            manifest = root / "m.json"
            manifest.write_text(
                json.dumps(
                    [
                        {
                            "language": "zh",
                            "device": "cpu",
                            "noise": "quiet",
                            "model": "fake",
                            "wav": "zh.wav",
                            "reference": "今天有二十个人",
                        }
                    ]
                ),
                encoding="utf-8",
            )

            class ZhFakeSession:
                def __init__(
                    self,
                    _e: object,
                    *,
                    vad: object = None,
                    options: LiveOptions,
                    recording_id: str,
                    on_event: object,
                ) -> None:
                    self._on_event = on_event

                def feed(self, pcm: bytes, *, timeout: float | None = 0) -> bool:
                    return True

                def finish(self) -> None:
                    self._on_event(
                        Commit(0, SAMPLE_RATE, 0, "speech", 1, "今天有20个人")
                    )
                    self._on_event(End("completed", SAMPLE_RATE, 1, 0))

            report = run_live_manifest(manifest, session_cls=ZhFakeSession)
            grp = report["groups"][0]
            self.assertGreater(grp["raw"]["rate"], 0.0)
            self.assertEqual(grp["normalized"]["rate"], 0.0)
            self.assertAlmostEqual(
                grp["format_error_delta"], grp["raw"]["rate"], places=6
            )

    def test_validation_errors_never_leak_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = root / "secret_missing_file.json"
            with self.assertRaises(OSError) as ctx:
                run_live_manifest(bad, session_cls=object)  # type: ignore[arg-type]
            self.assertNotIn("secret_missing_file", str(ctx.exception))

    def test_engine_failure_and_gaps_are_reported_and_cli_exits_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_tone_wav(root / "a.wav", seconds=1.0)
            _write_tone_wav(root / "b.wav", seconds=1.0)
            manifest = root / "m.json"
            manifest.write_text(
                json.dumps(
                    [
                        {
                            "language": "en",
                            "device": "cpu",
                            "noise": "quiet",
                            "model": "fake",
                            "wav": "a.wav",
                            "reference": "hello",
                        },
                        {
                            "language": "en",
                            "device": "cpu",
                            "noise": "quiet",
                            "model": "fake",
                            "wav": "b.wav",
                            "reference": "world",
                        },
                    ]
                ),
                encoding="utf-8",
            )

            class FailingFakeSession:
                def __init__(
                    self,
                    _e: object,
                    *,
                    vad: object = None,
                    options: LiveOptions,
                    recording_id: str,
                    on_event: object,
                ) -> None:
                    self._on_event = on_event

                def feed(self, pcm: bytes, *, timeout: float | None = 0) -> bool:
                    return True

                def finish(self) -> object:
                    self._on_event(Commit(0, SAMPLE_RATE, 0, "speech", 1, "hello"))
                    self._on_event(
                        Commit(SAMPLE_RATE, 2 * SAMPLE_RATE, 1, "gap", reason="overrun")
                    )
                    prob = Problem(
                        "engine-failed",
                        "output-limit",
                        True,
                        2 * SAMPLE_RATE,
                        "Call resume()",
                    )
                    self._on_event(prob)

                    class _Rep:
                        state = "recoverable"
                        confirmed_sample = 2 * SAMPLE_RATE
                        gaps = 1
                        problem = prob

                    return _Rep()

            report = run_live_manifest(manifest, session_cls=FailingFakeSession)
            grp = report["groups"][0]
            self.assertEqual(grp["state"], "recoverable")
            self.assertEqual(grp["gaps"], 1)
            self.assertGreater(grp["missing_seconds"], 0.0)
            self.assertEqual(len(grp["problems"]), 1)
            self.assertEqual(grp["problems"][0]["code"], "engine-failed")
            self.assertEqual(grp["problems"][0]["detail"], "output-limit")
            human = _format_human(report)
            self.assertIn("state=recoverable", human)
            self.assertIn("engine-failed", human)

            # CLI must exit non-zero when any group is not completed.
            import contextlib
            import io

            with (
                mock.patch.object(bench_live, "run_live_manifest", return_value=report),
                mock.patch(
                    "local_voice_runtime.engines.select_engine", return_value=object
                ),
                mock.patch("local_voice_runtime.vad.select_vad", return_value=object()),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                with self.assertRaises(SystemExit) as ctx:
                    bench_live.main([str(manifest), "--json"])
                self.assertEqual(ctx.exception.code, 1)

    def test_last_voiced_sample_handles_white_noise(self) -> None:
        rng = random.Random(7)
        # Speech in [0..16000], silence in [16000..32000], plus +15 dB white noise throughout.
        sig = [
            8000.0 * math.sin(2.0 * math.pi * 300.0 * i / SAMPLE_RATE)
            if i < 16000
            else 0.0
            for i in range(32000)
        ]
        sig_rms = math.sqrt(sum(v * v for v in sig[:16000]) / 16000)
        noise_rms = sig_rms / (10.0 ** (15.0 / 20.0))
        noisy = [
            max(-32768, min(32767, round(v + rng.gauss(0.0, noise_rms)))) for v in sig
        ]
        pcm = struct.pack("<32000h", *noisy)
        end = _last_voiced_sample(pcm)
        self.assertLessEqual(abs(end - 16000), 1024)

    def test_importable_without_resource_module(self) -> None:
        code = (
            "import sys; sys.modules['resource'] = None; "
            # Linux still has a value then, from /proc. A Mac and Windows have none.
            "import bench_live, bench_wer_cer; peak = bench_live._max_rss_kib(); assert type(peak) is int and peak >= 0;"
            # One set of rules on every system: a private copy for Windows still had the old ones.
            "assert bench_live.normalize_english_words('café') == ['café']"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(Path(__file__).resolve().parent),
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_virtual_clock_controller_tracks_engine_time(self) -> None:
        ctrl = bench_live._VirtualClockController(frame_samples=512)

        class _StubEngine:
            info = object()

            def run(self, req: object) -> str:
                import time

                time.sleep(0.05)
                return "ok"

            def close(self) -> None:
                pass

        wrapped_factory = ctrl.wrap_engine_factory(_StubEngine)
        eng = wrapped_factory()
        ctrl._submitted_count = 1
        ctrl.finish_feeding()

        class _Req:
            start_sample = 0
            pcm = b"\x00\x00" * 16000
            final = True

            @staticmethod
            def cancelled() -> bool:
                return False

        self.assertEqual(eng.run(_Req()), "ok")
        done_t = ctrl.done_time(0, 16000, True)
        self.assertIsNotNone(done_t)
        assert done_t is not None
        # Request ended at 1.0 s + ~0.05 s engine cost.
        self.assertGreaterEqual(done_t, 1.04)
        self.assertLess(done_t, 1.5)


class FirstPartialCoverageTests(unittest.TestCase):
    """A final is never a first partial, and an utterance without one is counted and not hidden."""

    def report(self, partials_of, *, final_delay_s=0.4, clips=4, final="hello there"):
        """`partials_of(i)` gives (seconds after the onset, text) for utterance i. Onset: 0.2 s into each clip."""
        clock = _ManualClock()

        class Session:
            def __init__(self, _engine, *, vad=None, options, recording_id, on_event):
                self.emit = on_event

            def feed(self, pcm, *, timeout=0):
                return True

            def finish(self):
                for i in range(clips):
                    start = 2 * i * SAMPLE_RATE
                    onset = start / SAMPLE_RATE + 0.2
                    for revision, (delay, text) in enumerate(partials_of(i)):
                        clock.t = onset + delay
                        self.emit(Partial(start, start + 9000 + revision, i, revision, "", text))
                    clock.t = (start + SAMPLE_RATE) / SAMPLE_RATE + final_delay_s
                    self.emit(Commit(start, start + SAMPLE_RATE, i, "speech", 9, final))
                self.emit(End("completed", 2 * clips * SAMPLE_RATE, clips, 0))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = []
            for i in range(clips):
                _write_tone_wav(root / f"{i}.wav")
                rows.append({"language": "en", "device": "d", "noise": "q", "model": "m", "wav": f"{i}.wav",
                             "reference": "hello there"})
            (root / "m.json").write_text(json.dumps(rows), encoding="utf-8")
            report = run_live_manifest(root / "m.json", session_cls=Session, clock=clock)
        (group,) = report["groups"]
        coverage, first = group["partial_coverage"], group["latency_ms"]["first_partial"]
        self.assertEqual(coverage["utterances"], coverage["with_partial"] + coverage["without_partial"])
        self.assertEqual(first["n"], coverage["with_partial"] - coverage["first_word_never_matched"])
        return report, group

    def test_no_utterance_has_a_partial(self) -> None:
        report, group = self.report(lambda i: [])
        self.assertEqual(group["partial_coverage"], {
            "utterances": 4, "with_partial": 0, "without_partial": 4, "first_word_never_matched": 0,
            "partials": 0, "partials_after_final": 0, "partials_without_time": 0,
        })
        for name in ("first_partial", "first_any_partial"):
            self.assertEqual(group["latency_ms"][name], summarize_samples([]))
        self.assertEqual(group["latency_ms"]["speech_end_to_final"]["n"], 4)
        self.assertIn("without_partial=4/4", _format_human(report))

    def test_half_of_the_utterances_have_a_partial(self) -> None:
        report, group = self.report(lambda i: [(0.4, "hello")] if i % 2 == 0 else [])
        self.assertEqual((group["partial_coverage"]["with_partial"], group["partial_coverage"]["without_partial"]),
                         (2, 2))
        self.assertEqual(group["latency_ms"]["first_partial"], summarize_samples([400, 400]))
        self.assertIn("without_partial=2/4", _format_human(report))
        self.assertEqual(report["pooled"]["partial_coverage"], group["partial_coverage"])

    def test_every_utterance_has_a_partial(self) -> None:
        _, group = self.report(lambda i: [(0.3 + i / 10, "hello"), (0.7, "hello there")])
        self.assertEqual(group["partial_coverage"]["without_partial"], 0)
        self.assertEqual(group["partial_coverage"]["partials"], 8)
        self.assertEqual(group["latency_ms"]["first_partial"], summarize_samples([300, 400, 500, 600]))

    def test_a_preview_with_another_first_word_is_named(self) -> None:
        _, group = self.report(lambda i: [(0.3, "yellow")] if i else [(0.3, "yellow"), (0.5, "hello")])
        self.assertEqual(group["partial_coverage"]["first_word_never_matched"], 3)
        self.assertEqual(group["partial_coverage"]["without_partial"], 0)
        self.assertEqual(group["latency_ms"]["first_partial"], summarize_samples([500]))
        self.assertEqual(group["latency_ms"]["first_any_partial"], summarize_samples([300] * 4))

    def test_a_late_final_does_not_move_the_first_partial(self) -> None:
        for delay in (0.0, 0.4, 5.0):
            _, group = self.report(lambda i: [(0.4, "hello")] if i % 2 else [], final_delay_s=delay)
            self.assertEqual(group["latency_ms"]["first_partial"], summarize_samples([400, 400]))
            self.assertLess(group["latency_ms"]["first_partial"]["max"], 800 + 1000 * delay)

    def test_an_empty_or_late_partial_is_no_preview(self) -> None:
        _, group = self.report(lambda i: [(0.4, " "), (9, "hello")], clips=1)
        self.assertEqual((group["partial_coverage"]["without_partial"], group["partial_coverage"]["partials"]), (1, 2))
        self.assertEqual(group["partial_coverage"]["partials_after_final"], 1)
        self.assertEqual(group["latency_ms"]["first_partial"]["n"], 0)

    def test_prefix_error_measures_the_preview_against_the_final(self) -> None:
        for text, rate in (("hello", 0.0), ("hello there", 0.0), ("yellow", 1.0), ("hello where", 0.5)):
            _, group = self.report(lambda i, text=text: [(0.4, text)])
            self.assertEqual(group["partial_prefix_error"], {"partials": 4, "mean": rate}, text)
        _, group = self.report(lambda i: [])
        self.assertEqual(group["partial_prefix_error"], {"partials": 0, "mean": None})


class DecodeAudioTests(unittest.TestCase):
    """What the engine is asked for, in samples, through the real session on the virtual clock."""

    class Engine:
        info = EngineInfo("instant")

        def run(self, request: object) -> Recognition:
            return Recognition("canaryword")

        def close(self) -> None:
            pass

    def run_bench(self, seconds: float = 10.0, **options):
        with tempfile.TemporaryDirectory() as tmp:
            _write_tone_wav(Path(tmp) / "a.wav", seconds)
            row = {"language": "en", "device": "d", "noise": "q", "model": "m", "wav": "a.wav", "reference": "canaryword"}
            manifest = Path(tmp) / "m.json"
            manifest.write_text(json.dumps([row]), encoding="utf-8")
            options.setdefault("vad", ContinuousVad())
            return run_live_manifest(manifest, engine_factory=self.Engine, **options)

    def test_ranges_add_up_and_a_window_is_timed(self) -> None:
        report = self.run_bench(decode_ranges=True)
        (group,) = report["groups"]
        audio = group["decode_audio"]
        ranges = audio.pop("ranges")
        partials = [(start, end) for start, end, final in ranges if not final]
        finals = [(start, end) for start, end, final in ranges if final]
        self.assertEqual(audio, {
            "partial_requests": len(partials),
            "partial_seconds": round(sum(end - start for start, end in partials) / SAMPLE_RATE, 3),
            "final_requests": 1,
            "final_seconds": 11.0,
            "sent_seconds": round(sum(end - start for start, end in partials + finals) / SAMPLE_RATE, 3),
            "unique_seconds": 11.0,
            "repeated_seconds": round(sum(end - start for start, end in partials) / SAMPLE_RATE, 3),
        })
        self.assertTrue(any(start for start, _ in partials), "no window")
        coverage = group["partial_coverage"]
        self.assertGreater(coverage["partials"], 35)
        self.assertEqual((coverage["partials_without_time"], coverage["without_partial"]), (0, 0))
        self.assertEqual(report["pooled"]["decode_audio"], audio)
        self.assertNotIn("canaryword", json.dumps(report))

    def test_ranges_are_left_out_by_default(self) -> None:
        (group,) = self.run_bench(3.0)["groups"]
        self.assertNotIn("ranges", group["decode_audio"])

    def test_the_whole_utterance_option_sends_more_audio(self) -> None:
        sent = {}
        for full in (4, 30):
            (group,) = self.run_bench(options=LiveOptions(partial_full_s=full))["groups"]
            sent[full] = group["decode_audio"]["repeated_seconds"]
        self.assertGreater(sent[30], 4 * sent[4])

    def test_real_time_pace_is_counted_too(self) -> None:
        (group,) = self.run_bench(1.0, pace=1)["groups"]
        self.assertGreater(group["decode_audio"]["partial_requests"], 1)
        self.assertEqual(group["decode_audio"]["final_seconds"], 2.0)

    def test_a_session_without_an_engine_host_has_no_count(self) -> None:
        """Unknown is not zero."""
        report, group = FirstPartialCoverageTests("report").report(lambda i: [])
        self.assertIsNone(group["decode_audio"])
        self.assertIsNone(report["pooled"]["decode_audio"])

    def test_command_options(self) -> None:
        seen = {}

        def fake(manifest, **options):
            seen.update(options)
            return {"groups": []}

        with mock.patch.object(bench_live, "run_live_manifest", fake), \
                mock.patch("local_voice_runtime.engines.select_engine", lambda *a, **k: self.Engine), \
                mock.patch("builtins.print"):
            bench_live.main(["m.json", "--json", "--partial-full-s", "30", "--continuous", "--decode-ranges"])
        self.assertEqual(seen["options"], LiveOptions(partial_full_s=30))
        self.assertIsInstance(seen["vad"], ContinuousVad)
        self.assertTrue(seen["decode_ranges"])


if __name__ == "__main__":
    unittest.main()
