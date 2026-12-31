"""Tests for Goal 1 honest benchmark extensions in bench_live.py and bench_review.py.

Verifies B1 (single vs mixed separation), B2 (embedded words error rate), B3/B4 (expanded
entities and category slices), A5 (delay breakdown), optional post-utterance review scoring,
manifest SHA-256 freezing, C8 word-level metrics + bootstrap 95% CIs, and zero privacy leaks.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import struct
import tempfile
import time
import unittest
from unittest import mock
import wave

import bench_live
import bench_review
from bench_live import (
    ContinuousVad,
    _format_human,
    _score_embedded_words_clip,
    run_live_manifest,
)
from bench_review import compute_word_level_metrics
from local_voice import SAMPLE_RATE
from local_voice_runtime.contracts import (
    Commit,
    End,
    EngineInfo,
    LiveOptions,
    Partial,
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


class EmbeddedWordsAlignmentTests(unittest.TestCase):
    def test_auto_extracts_latin_in_cjk_and_aligns_accurately(self) -> None:
        # CJK-dominant with 2 embedded English words: "deploy" (matched) and "AlphaCluster" (substituted).
        ref = "我们今天要 deploy 一个 AlphaCluster 集群"
        hyp = "我们今天要 deploy 一个 alpha 集群"
        correct, total = _score_embedded_words_clip(ref, hyp)
        self.assertEqual((correct, total), (1, 2))

        # Exact match gives 2/2.
        self.assertEqual(
            _score_embedded_words_clip(ref, "我们今天要 deploy 一个 AlphaCluster 集群"),
            (2, 2),
        )

    def test_auto_extracts_cjk_in_latin_dominant_sentence(self) -> None:
        ref = "Please review the 人工智能 paper today"
        hyp = "Please review the 人工只能 paper today"
        # 4 CJK chars: 人, 工, 智(wrong), 能 -> 3/4 correct.
        correct, total = _score_embedded_words_clip(ref, hyp)
        self.assertEqual((correct, total), (3, 4))

    def test_explicit_embedded_words_override_auto_detection(self) -> None:
        ref = "请检查这个 pull request 和 API 文档"
        hyp = "请检查这个 pull request 和 爱皮 文档"
        correct, total = _score_embedded_words_clip(
            ref, hyp, explicit_embedded=["pull request", "API"]
        )
        self.assertEqual((correct, total), (1, 2))


class HonestBenchLiveTests(unittest.TestCase):
    def test_b1_b2_b3_b4_manifest_sha256_review_and_privacy(self) -> None:
        canary_file = "secretvoicefile"
        canary_word = "zanzibarcanary"

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for idx in range(3):
                _write_tone_wav(root / f"{canary_file}_{idx}.wav", seconds=1.0)

            rows = [
                {
                    "language": "en",
                    "device": "cpu",
                    "noise": "quiet",
                    "model": "fake",
                    "wav": f"{canary_file}_0.wav",
                    "reference": f"{canary_word} not twenty dollars on 2026-05-01 for BetaStore",
                    "category": "clean",
                    "tags": ["technical_terms"],
                    "numbers": ["20"],
                    "amounts": ["$20"],
                    "currency": ["$20"],
                    "dates": ["2026-05-01"],
                    "negation": ["not"],
                    "technical_terms": ["BetaStore"],
                },
                {
                    "language": "zh",
                    "device": "cpu",
                    "noise": "quiet",
                    "model": "fake",
                    "wav": f"{canary_file}_1.wav",
                    "reference": "今天不要忘记五十元",
                    "category": "fast",
                    "tags": ["homophones"],
                    "numbers": ["50"],
                    "amounts": ["50元"],
                    "negation": ["不"],
                    "homophones": ["忘记"],
                },
                {
                    "language": "zh-en",
                    "device": "cpu",
                    "noise": "noisy",
                    "model": "fake",
                    "wav": f"{canary_file}_2.wav",
                    "reference": "我们合并了 pull request 并部署了 AlphaCluster",
                    "category": "noise",
                    "tags": ["technical_terms"],
                    "embedded_words": ["pull request", "AlphaCluster"],
                },
            ]
            manifest = root / "frozen_manifest.json"
            manifest_bytes = json.dumps(rows, ensure_ascii=False).encode("utf-8")
            manifest.write_bytes(manifest_bytes)
            expected_sha = hashlib.sha256(manifest_bytes).hexdigest()

            terms_path = root / "terms.json"
            terms_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "pairs": [
                            {"source": "beta star", "target": "BetaStore", "kind": "homophone"},
                            {"source": "alpha luster", "target": "AlphaCluster", "kind": "homophone"},
                        ],
                    }
                ),
                encoding="utf-8",
            )

            hyps_by_rec = {
                "bench-en": f"{canary_word} not $20 on 2026-05-01 for beta star",
                "bench-zh": "今天不要忘记五十元",
                "bench-zh-en": "我们合并了 pull request 并部署了 alpha luster",
            }

            class MultiLangFakeSession:
                def __init__(self, _e, *, vad=None, options, recording_id, on_event):
                    self._rec = recording_id
                    self._on_event = on_event

                def feed(self, pcm, *, timeout=0):
                    return True

                def finish(self):
                    text = hyps_by_rec[self._rec]
                    self._on_event(Commit(0, SAMPLE_RATE, 0, "speech", 1, text))
                    self._on_event(End("completed", SAMPLE_RATE, 1, 0))

            report = run_live_manifest(
                manifest,
                session_cls=MultiLangFakeSession,
                review_terms=terms_path,
            )

            # Manifest checksum freezing.
            self.assertEqual(report["manifest_sha256"], expected_sha)

            # B1: single vs mixed separation.
            blt = report["by_language_type"]
            self.assertEqual(blt["single_language"]["groups"], 2)
            self.assertEqual(blt["single_language"]["languages"], ["en", "zh"])
            self.assertEqual(blt["mixed_language"]["groups"], 1)
            self.assertEqual(blt["mixed_language"]["languages"], ["zh-en"])
            self.assertGreater(blt["mixed_language"]["normalized"]["rate"], 0.0)

            # B2: embedded words error rate alone (1 of 2 matched before review).
            mixed_grp = next(g for g in report["groups"] if g["language"] == "zh-en")
            self.assertEqual(mixed_grp["embedded_words"]["correct"], 1)
            self.assertEqual(mixed_grp["embedded_words"]["total"], 2)
            self.assertAlmostEqual(mixed_grp["embedded_words"]["accuracy"], 0.5)
            self.assertAlmostEqual(mixed_grp["embedded_words"]["error_rate"], 0.5)
            self.assertEqual(report["pooled"]["embedded_words"], mixed_grp["embedded_words"])

            # B3: separate entity recall buckets.
            en_grp = next(g for g in report["groups"] if g["language"] == "en")
            recall = en_grp["entity_recall"]
            for key in ("numbers", "amounts", "currency", "dates", "negation", "technical_terms"):
                self.assertIn(key, recall)
            self.assertEqual(recall["negation"]["recall"], 1.0)
            self.assertEqual(recall["dates"]["recall"], 1.0)
            self.assertEqual(recall["amounts"]["recall"], 1.0)
            self.assertEqual(recall["technical_terms"]["recall"], 0.0)

            # B4: category slices reported cleanly.
            by_cat = report["by_category"]
            for cat in ("clean", "fast", "noise", "technical_terms", "homophones"):
                self.assertIn(cat, by_cat)
            self.assertEqual(by_cat["fast"]["normalized"]["rate"], 0.0)
            self.assertEqual(by_cat["technical_terms"]["clips"], 2)

            # Post-utterance review scoring fixed both "post grass" and "cooper netties" with 0 damage!
            self.assertEqual(report["pooled"]["review"]["applied_edits"], 2)
            self.assertGreaterEqual(report["pooled"]["review"]["corrected_words"], 2)
            self.assertEqual(report["pooled"]["review"]["damaged_words"], 0)
            self.assertEqual(report["pooled"]["review"]["damage_rate_per_2000"], 0.0)
            self.assertEqual(report["pooled"]["review"]["errors_removed_rate"], 1.0)

            # Privacy: zero references, hypotheses, terms, or filenames in JSON or human output.
            dumped = json.dumps(report, ensure_ascii=False)
            human = _format_human(report)
            for secret in (canary_file, canary_word, "BetaStore", "AlphaCluster", "luster", "忘记"):
                self.assertNotIn(secret, dumped)
                self.assertNotIn(secret, human)

    def test_a5_delay_breakdown_virtual_and_realtime(self) -> None:
        class SlowStubEngine:
            info = EngineInfo("slow-stub")

            def run(self, request):
                time.sleep(0.025)
                return Recognition("hello world")

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_tone_wav(root / "clip.wav", seconds=1.2)
            manifest = root / "m.json"
            manifest.write_text(
                json.dumps(
                    [
                        {
                            "language": "en",
                            "device": "cpu",
                            "noise": "quiet",
                            "model": "slow-stub",
                            "wav": "clip.wav",
                            "reference": "hello world",
                        }
                    ]
                ),
                encoding="utf-8",
            )

            for pace in (0, 1):
                with self.subTest(pace=pace):
                    report = run_live_manifest(
                        manifest,
                        engine_factory=SlowStubEngine,
                        vad=ContinuousVad(),
                        pace=pace,
                    )
                    (grp,) = report["groups"]
                    bd = grp["latency_ms"]["breakdown"]
                    fp = bd["first_partial"]
                    fin = bd["final"]

                    # First partial breakdown populated with positive engine time (>= 20 ms)
                    # and true sample-0 onset (~320 ms detector wait, not 120 ms).
                    self.assertGreaterEqual(fp["detector_wait_ms"]["n"], 1)
                    self.assertGreaterEqual(fp["detector_wait_ms"]["median"], 280.0)
                    self.assertGreaterEqual(fp["queue_wait_ms"]["n"], 1)
                    self.assertGreaterEqual(fp["engine_time_ms"]["median"], 20.0)

                    # Final breakdown populated with all 4 components.
                    for comp in ("detector_wait_ms", "queue_wait_ms", "engine_time_ms", "endpoint_wait_ms"):
                        self.assertGreaterEqual(fin[comp]["n"], 1)
                        self.assertIsNotNone(fin[comp]["median"])
                        self.assertGreaterEqual(fin[comp]["median"], 0.0)
                    self.assertGreaterEqual(fin["engine_time_ms"]["median"], 20.0)

                    # Pooled breakdown matches single group.
                    self.assertEqual(report["pooled"]["latency_ms"]["breakdown"], bd)

    def test_merged_commit_partitions_tokens_cleanly_across_categories(self) -> None:
        """Two clips in distinct categories merged into one perfect commit must both score 0.0."""
        class MergedEngine:
            info = EngineInfo("merged")

            def run(self, request):
                return Recognition("red blue")

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_tone_wav(root / "a.wav", seconds=0.5)
            _write_tone_wav(root / "b.wav", seconds=0.5)
            manifest = root / "m.json"
            manifest.write_text(
                json.dumps(
                    [
                        {
                            "language": "en",
                            "device": "cpu",
                            "noise": "quiet",
                            "model": "merged",
                            "wav": "a.wav",
                            "reference": "red",
                            "category": "cat_a",
                        },
                        {
                            "language": "en",
                            "device": "cpu",
                            "noise": "quiet",
                            "model": "merged",
                            "wav": "b.wav",
                            "reference": "blue",
                            "category": "cat_b",
                        },
                    ]
                ),
                encoding="utf-8",
            )
            report = run_live_manifest(
                manifest,
                engine_factory=MergedEngine,
                vad=ContinuousVad(),
                pace=0,
            )
            self.assertEqual(report["groups"][0]["normalized"]["rate"], 0.0)
            self.assertEqual(report["by_category"]["cat_a"]["normalized"]["rate"], 0.0)
            self.assertEqual(report["by_category"]["cat_b"]["normalized"]["rate"], 0.0)

    def test_merged_commit_preserves_unnormalized_number_recall(self) -> None:
        """Merged commits spanning two clips must preserve Chinese/English number words for recall."""
        class ZhMergedEngine:
            info = EngineInfo("zh-merged")

            def run(self, request):
                return Recognition("三点出发二十五个人")

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_tone_wav(root / "a.wav", seconds=0.5)
            _write_tone_wav(root / "b.wav", seconds=0.5)
            manifest = root / "m.json"
            manifest.write_text(
                json.dumps(
                    [
                        {
                            "language": "zh",
                            "device": "cpu",
                            "noise": "quiet",
                            "model": "zh-merged",
                            "wav": "a.wav",
                            "reference": "三点出发",
                            "numbers": ["三点"],
                        },
                        {
                            "language": "zh",
                            "device": "cpu",
                            "noise": "quiet",
                            "model": "zh-merged",
                            "wav": "b.wav",
                            "reference": "二十五个人",
                            "numbers": ["二十五"],
                        },
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            report = run_live_manifest(
                manifest,
                engine_factory=ZhMergedEngine,
                vad=ContinuousVad(),
                pace=0,
            )
            recall = report["groups"][0]["entity_recall"]["numbers"]
            self.assertEqual(recall["hits"], 2)
            self.assertEqual(recall["total"], 2)
            self.assertEqual(recall["recall"], 1.0)

    def test_incremental_wrapper_groups_final_delta_and_open_time_without_deadlock(self) -> None:
        """Final delta push + finish() must count as ONE request with cumulative engine time."""
        import inspect

        class _IncEngine:
            info = EngineInfo("inc-stub")

            def run(self, req):
                return Recognition("hello")

            def open(self, req):
                time.sleep(0.01)

                class _Dec:
                    def push(self, pcm):
                        time.sleep(0.015)
                        return Recognition("hello")

                    def finish(self):
                        time.sleep(0.015)
                        return Recognition("hello world")

                    def close(self):
                        pass

                return _Dec()

            def close(self):
                pass

        # Virtual clock wrapper: final delta push must NOT create a partial or deadlock.
        ctrl = bench_live._VirtualClockController(frame_samples=512)
        host = ctrl.make_host(_IncEngine)
        self.assertIn("on_timing", inspect.signature(host.submit).parameters)
        host.close()

        wrapped = ctrl.wrap_engine_factory(_IncEngine)()
        ctrl._submitted_count = 1
        ctrl._submit_t[(0, 4000, False)] = 0.25
        ctrl._submit_t[(0, 8000, True)] = 0.50
        ctrl.finish_feeding()

        req_open = type("_R", (), {"start_sample": 0, "pcm": b"", "final": False, "cancelled": staticmethod(lambda: False)})()
        dec = wrapped.open(req_open)
        dec.push(b"\x00\x00" * 4000)  # partial: open (10ms) + push (15ms) >= 20ms
        pt = ctrl.call_timing(0, 4000, False)
        self.assertIsNotNone(pt)
        assert pt is not None
        self.assertGreaterEqual(pt[4], 20.0)

        # Final request: push(delta) + finish() grouped as ONE request (no partial at 8000).
        dec.push(b"\x00\x00" * 4000)
        self.assertIsNone(ctrl.call_timing(0, 8000, False))
        dec.finish()
        ft = ctrl.call_timing(0, 8000, True)
        self.assertIsNotNone(ft)
        assert ft is not None
        self.assertGreaterEqual(ft[4], 25.0)  # delta (15ms) + finish (15ms)
        dec.close()

        # Real-time recorder: delta push must count as engine time, NOT queue wait.
        t0 = time.perf_counter()
        rec = bench_live._RealtimeTimingRecorder(time.perf_counter, t0)
        rt_host = bench_live._recording_host(_IncEngine, [], rec)
        self.assertIn("on_timing", inspect.signature(rt_host.submit).parameters)
        rt_host.close()

        rt_eng = rec.wrap_engine_factory(_IncEngine)()
        rec.record_submit((0, 4000, False))
        rt_dec = rt_eng.open(req_open)
        rt_dec.push(b"\x00\x00" * 4000)
        rt_pt = rec.call_timing(0, 4000, False)
        self.assertIsNotNone(rt_pt)
        assert rt_pt is not None
        self.assertGreaterEqual(rt_pt[4], 20.0)  # open + push

        rec.record_submit((0, 8000, True))
        rt_dec.push(b"\x00\x00" * 4000)
        self.assertIsNone(rec.call_timing(0, 8000, False))
        rt_dec.finish()
        rt_ft = rec.call_timing(0, 8000, True)
        self.assertIsNotNone(rt_ft)
        assert rt_ft is not None
        self.assertGreaterEqual(rt_ft[4], 25.0)  # delta + finish in engine_time_ms
        self.assertLess(rt_ft[3], 12.0)  # queue_wait_ms did NOT absorb the 15ms delta push!
        rt_dec.close()

    def test_cli_review_terms_option(self) -> None:
        seen: dict[str, object] = {}

        def fake_run(manifest, **kwargs):
            seen.update(kwargs)
            return {"groups": []}

        class _Dummy:
            info = EngineInfo("dummy")

        with (
            mock.patch.object(bench_live, "run_live_manifest", fake_run),
            mock.patch("local_voice_runtime.engines.select_engine", lambda *a, **k: _Dummy),
            mock.patch("builtins.print"),
        ):
            bench_live.main(["m.json", "--json", "--continuous", "--review-terms", "t.json"])
        self.assertEqual(seen["review_terms"], Path("t.json"))


class HonestBenchReviewC8Tests(unittest.TestCase):
    def test_c8_word_level_metrics_and_bootstrap_ci(self) -> None:
        triples = [
            # 1 error fixed ("beta star" -> "BetaStore"): 1 corrected, 0 damaged, 2 correct reviewed.
            ("check BetaStore today", "check beta star today", "check BetaStore today"),
            # 1 error missed: 0 corrected, 1 missed, 2 correct reviewed.
            ("deploy AlphaCluster now", "deploy alpha now", "deploy alpha now"),
            # 1 correct word damaged ("fail" -> "file"): 0 corrected, 1 damaged, 4 correct reviewed.
            ("the build will fail", "the build will fail", "the build will file"),
            # 1 spurious insertion added by review: counts as 1 damaged word!
            ("hello world", "hello world", "hello bogus world"),
        ]
        res = compute_word_level_metrics(triples, bootstrap_samples=400, seed=42)
        self.assertEqual(res["cases"], 4)
        self.assertEqual(res["corrected_words"], 1)
        self.assertEqual(res["missed_words"], 1)
        self.assertEqual(res["damaged_words"], 2)
        self.assertEqual(res["correct_words_reviewed"], 10)
        # errors_before = 2 (post grass) + 1 (cooper) = 3
        # errors_after = 0 + 1 (cooper) + 1 (file) + 1 (bogus) = 3 -> net errors_removed_rate = 0.0!
        self.assertEqual(res["errors_before"], 3)
        self.assertEqual(res["errors_after"], 3)
        self.assertEqual(res["errors_removed_rate"], 0.0)
        self.assertAlmostEqual(res["damage_rate_per_2000"], 400.0, places=4)  # type: ignore[arg-type]

        ci = res["ci95"]
        assert isinstance(ci, dict)
        self.assertEqual(ci["bootstrap_samples"], 400)
        self.assertLessEqual(ci["errors_removed_rate"]["low"], ci["errors_removed_rate"]["high"])
        self.assertLessEqual(ci["damage_rate_per_2000"]["low"], ci["damage_rate_per_2000"]["high"])

    def test_c8_zero_damage_exact_upper_bound_and_single_case_ci(self) -> None:
        # 0 damaged out of 1,000 words: exact 95% upper bound is ~5.98/2000 (> 1.0), NOT 0.0!
        sentence_50 = " ".join(f"word{i}" for i in range(50))
        triples_1000 = [(sentence_50, sentence_50, sentence_50) for _ in range(20)]
        r1000 = compute_word_level_metrics(triples_1000, bootstrap_samples=200, seed=7)
        self.assertEqual(r1000["correct_words_reviewed"], 1000)
        self.assertEqual(r1000["damaged_words"], 0)
        self.assertGreater(r1000["damage_rate_per_2000_upper_95"], 5.9)
        self.assertLess(r1000["damage_rate_per_2000_upper_95"], 6.1)
        self.assertFalse(r1000["meets_damage_gate_95"])
        self.assertGreater(r1000["ci95"]["damage_rate_per_2000"]["high"], 5.9)  # type: ignore[index]

        # 0 damaged out of 6,000 words: exact 95% upper bound <= 1.0/2000 -> meets gate!
        triples_6000 = [(sentence_50, sentence_50, sentence_50) for _ in range(120)]
        r6000 = compute_word_level_metrics(triples_6000, bootstrap_samples=100, seed=7)
        self.assertEqual(r6000["correct_words_reviewed"], 6000)
        self.assertLessEqual(r6000["damage_rate_per_2000_upper_95"], 1.0)
        self.assertTrue(r6000["meets_damage_gate_95"])

        # Single case must report None for bootstrap CIs (never a fake zero-width interval).
        r1 = compute_word_level_metrics([("hello world", "hello word", "hello world")], bootstrap_samples=100)
        self.assertIsNone(r1["ci95"]["errors_removed_rate"])  # type: ignore[index]
        self.assertIsNone(r1["ci95"]["damage_rate_per_2000"])  # type: ignore[index]
        self.assertIsNotNone(r1["damage_rate_per_2000_upper_95"])

    def test_c8_large_4000_word_alignment_stays_fast(self) -> None:
        ref = " ".join(f"tok{i}" for i in range(4000))
        words = ref.split()
        before_words = list(words)
        before_words[500] = "wrongalpha"
        before_words[2500] = "wrongbeta"
        t0 = time.perf_counter()
        res = compute_word_level_metrics([(ref, " ".join(before_words), ref)], bootstrap_samples=10)
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 2.0)
        self.assertEqual(res["corrected_words"], 2)
        self.assertEqual(res["damaged_words"], 0)
        self.assertEqual(res["correct_words_reviewed"], 3998)

    def test_bench_review_run_includes_word_level_and_passes(self) -> None:
        report = bench_review.run()
        self.assertTrue(report["passed"])
        for section in ("glossary", "custom"):
            wl = report[section]["word_level"]  # type: ignore[index]
            self.assertGreater(wl["correct_words_reviewed"], 0)
            self.assertEqual(wl["damaged_words"], 0)
            self.assertEqual(wl["damage_rate_per_2000"], 0.0)
            self.assertGreater(wl["errors_removed_rate"], 0.9)
            self.assertIsNotNone(wl["ci95"]["errors_removed_rate"])
            self.assertIsNotNone(wl["ci95"]["damage_rate_per_2000"])


if __name__ == "__main__":
    unittest.main()
