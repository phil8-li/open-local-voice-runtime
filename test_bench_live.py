"""Tests for bench_live.py: normalizer, script mismatch, exact latency percentiles, and privacy."""

from __future__ import annotations

import json
import math
from pathlib import Path
import struct
import tempfile
import unittest
import wave

import bench_live
from bench_live import (
    NORMALIZER,
    _format_human,
    count_script_mismatch,
    normalize_eval_text,
    run_live_manifest,
    summarize_samples,
)
from local_voice import SAMPLE_RATE
from local_voice_runtime.contracts import Commit, End, LiveOptions, Partial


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

    def test_chinese_numbers_percent_currency(self) -> None:
        self.assertEqual(normalize_eval_text("二十", "zh"), "20")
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


if __name__ == "__main__":
    unittest.main()
