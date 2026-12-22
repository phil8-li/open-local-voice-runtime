import io
import itertools
import json
import os
import random
from tempfile import TemporaryDirectory
import wave
from unittest.mock import patch
from pathlib import Path
import subprocess
import sys
import unittest

import local_voice
from bench_wer_cer import (
    DEFAULT_HOLDOUT_SEED,
    HOLDOUT_CATEGORIES,
    HOLDOUT_LANGUAGES,
    align_edit_ops,
    build_synthetic_holdout,
    character_error_rate,
    corpus_cer,
    corpus_mixed_error_rate,
    corpus_proper_noun_recall,
    corpus_wer,
    evaluate_comparison_gate,
    false_insertion_metrics,
    mixed_error_rate,
    normalize_chinese_chars,
    normalize_english_words,
    normalize_mixed_tokens,
    proper_noun_recall,
    run_30min_segmented_replay,
    run_holdout_evaluation,
    run_latency_benchmark,
    run_lifecycle_stress,
    run_manifest,
    run_synthetic_benchmark,
    _pcm_chunks,
    word_error_rate,
)

REPO_ROOT = Path(__file__).resolve().parent


class WerCerTests(unittest.TestCase):
    def test_english_normalization(self):
        self.assertEqual(
            normalize_english_words("Hello, world! Don\u2019t stop \u2014 'go' forward."),
            ["hello", "world", "don't", "stop", "go", "forward"],
        )
        self.assertEqual(normalize_english_words("   ... --- "), [])

    def test_chinese_normalization(self):
        self.assertEqual(
            normalize_chinese_chars("你好，世界！今天 天气 很好。"),
            ["你", "好", "世", "界", "今", "天", "天", "气", "很", "好"],
        )
        self.assertEqual(
            normalize_chinese_chars("打开 AI 语音助手！"),
            ["打", "开", "a", "i", "语", "音", "助", "手"],
        )
        self.assertEqual(normalize_chinese_chars("，，  ！！"), [])

    def test_english_wer_exact_substitution_deletion_insertion(self):
        # Exact match ignoring case & punctuation
        exact = word_error_rate("Go forward ten meters!", "go forward ten meters")
        self.assertEqual(exact.rate, 0.0)
        self.assertEqual((exact.substitutions, exact.deletions, exact.insertions), (0, 0, 0))
        self.assertEqual(exact.reference_length, 4)

        # 1 substitution out of 4 words = 0.25
        sub = word_error_rate("go forward ten meters", "go backward ten meters")
        self.assertAlmostEqual(sub.rate, 0.25)
        self.assertEqual((sub.substitutions, sub.deletions, sub.insertions), (1, 0, 0))

        # 1 deletion out of 4 words = 0.25
        dele = word_error_rate("go forward ten meters", "go ten meters")
        self.assertAlmostEqual(dele.rate, 0.25)
        self.assertEqual((dele.substitutions, dele.deletions, dele.insertions), (0, 1, 0))

        # 2 insertions on 2-word reference = 1.0
        ins = word_error_rate("hello world", "um hello brave new world")
        self.assertAlmostEqual(ins.rate, 1.5)
        self.assertEqual((ins.substitutions, ins.deletions, ins.insertions), (0, 0, 3))
        self.assertEqual(ins.edits, 3)

    def test_chinese_cer_exact_and_edits(self):
        exact = character_error_rate("你好，世界！", "你好世界")
        self.assertEqual(exact.rate, 0.0)
        self.assertEqual(exact.reference_length, 4)

        # 1 substitution out of 6 chars
        sub = character_error_rate("今天天气很好", "今天天晴很好")
        self.assertAlmostEqual(sub.rate, 1 / 6)
        self.assertEqual((sub.substitutions, sub.deletions, sub.insertions), (1, 0, 0))

        # 1 deletion + 1 insertion
        mixed = character_error_rate("语音识别准确", "语音识准确吗")
        self.assertEqual(mixed.edits, 2)
        self.assertAlmostEqual(mixed.rate, 2 / 6)

    def test_empty_reference_edge_cases(self):
        both_empty = word_error_rate("", "   ")
        self.assertEqual(both_empty.rate, 0.0)
        self.assertEqual(both_empty.edits, 0)

        empty_ref_nonempty_hyp = word_error_rate("", "spurious words")
        self.assertEqual(empty_ref_nonempty_hyp.rate, 1.0)
        self.assertEqual(empty_ref_nonempty_hyp.insertions, 2)

        zh_empty = character_error_rate("，。", "测试")
        self.assertEqual(zh_empty.rate, 1.0)
        self.assertEqual(zh_empty.insertions, 2)

    def test_corpus_micro_averaging(self):
        # Utterance 1: 0/2 errors; Utterance 2: 2/6 errors -> micro WER = 2/8 = 0.25
        wer = corpus_wer(
            [
                ("one two", "one two"),
                ("a b c d e f", "a x c d e"),
            ]
        )
        self.assertEqual(wer.reference_length, 8)
        self.assertEqual(wer.edits, 2)
        self.assertAlmostEqual(wer.rate, 0.25)

        cer = corpus_cer(
            [
                ("你好", "你好"),
                ("一二三四五六", "一二三四五七"),
            ]
        )
        self.assertEqual(cer.reference_length, 8)
        self.assertEqual(cer.substitutions, 1)
        self.assertAlmostEqual(cer.rate, 1 / 8)

    def test_align_edit_ops_consistency(self):
        subs, dels, ins = align_edit_ops(["a", "b", "c"], ["a", "d", "c", "e"])
        self.assertEqual((subs, dels, ins), (1, 0, 1))

    def test_synthetic_benchmark_and_cli_json(self):
        report = run_synthetic_benchmark(durations_seconds=(1, 2), chunk_bytes=1600)
        self.assertTrue(report["synthetic_harness_validation"])
        self.assertEqual(len(report["runtime_benchmarks"]), 2)
        self.assertGreater(report["tracemalloc_peak_kib"], 0)
        self.assertGreater(report["process_max_rss_kib"], 0)
        self.assertIn("licensed audio", report["note"])

        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "bench_wer_cer.py"), "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        parsed = json.loads(proc.stdout)
        self.assertEqual(len(parsed["runtime_benchmarks"]), 3)


class StressHarnessTests(unittest.TestCase):
    @staticmethod
    def reference(a, b):
        # Unbanded tuple oracle with the original tie ordering.
        prev = [(j, 0, 0, j) for j in range(len(b) + 1)]
        for i, x in enumerate(a, 1):
            curr = [(i, 0, i, 0)]
            for j, y in enumerate(b, 1):
                if x == y:
                    curr.append(prev[j - 1])
                    continue
                pe, ps, pd, pi = prev[j - 1]
                de, ds, dd, di = prev[j]
                ie, is_, id_, ii = curr[-1]
                curr.append(min((pe + 1, ps + 1, pd, pi), (de + 1, ds, dd + 1, di),
                                (ie + 1, is_, id_, ii + 1)))
            prev = curr
        return prev[-1][1:]

    def test_affixes_ties_widening_and_full_fallback_against_oracle(self):
        short = [p for n in range(6) for p in itertools.product("ab", repeat=n)]
        for a, b in itertools.product(short, repeat=2):
            self.assertEqual(align_edit_ops(a, b), self.reference(a, b))
        rng = random.Random(42)
        for _ in range(250):
            a, b = (rng.choices("abcde", k=rng.randrange(1, 65)) for _ in range(2))
            self.assertEqual(align_edit_ops(a, b), self.reference(a, b))
        self.assertEqual(align_edit_ops("ab", "ba"), (0, 1, 1))
        self.assertEqual(align_edit_ops("x" * 257, "y" * 257), (257, 0, 0))

    def test_lazy_fixture_and_self_checks_detect_bad_results(self):
        for size in (1, 3, 11, 3200):
            self.assertEqual(b"".join(_pcm_chunks(120, size)), bytes.fromhex("1000f0ff") * 30)
        with patch("bench_wer_cer.decode", return_value=""):
            with self.assertRaisesRegex(AssertionError, "byte count"):
                run_synthetic_benchmark([1])
        with patch("bench_wer_cer.corpus_cer", return_value=None):
            with self.assertRaisesRegex(AssertionError, "counts"):
                run_synthetic_benchmark([1])

    def test_manifest_cli_groups_local_fixtures_and_hides_transcripts(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with wave.open(str(root / "clip.wav"), "wb") as audio:
                audio.setparams((1, 2, 16000, 0, "NONE", ""))
                audio.writeframes(bytes(32000))
            (root / "fixture_engine.py").write_text('''
from types import SimpleNamespace
class Engine:
    def __init__(self, language, model):
        self.text = "secret phrase" if language == "en" else "中文"
    def start_utt(self): pass
    def process_raw(self, data, no_search, full_utt): assert full_utt
    def end_utt(self): pass
    def hyp(self): return SimpleNamespace(hypstr=self.text)
''', encoding="utf-8")
            manifest = root / "cases.json"
            row = dict(wav="clip.wav", language="en", device="phone", noise="quiet",
                       model="test-v1", reference="secret phrase")
            rows = [row, dict(row, reference="secret phrase missing"),
                    dict(row, language="zh", reference="中午"), dict(row, device="laptop"),
                    dict(row, noise="street"), dict(row, model="test-v2")]
            manifest.write_text(json.dumps(rows), encoding="utf-8")
            result = subprocess.run([sys.executable, str(REPO_ROOT / "bench_wer_cer.py"),
                                     "--manifest", str(manifest), "--json", "--recognizer", "fixture_engine:Engine"],
                                    cwd=tmp, env={**os.environ, "PYTHONPATH": tmp}, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("secret", result.stdout)
            self.assertNotIn("中文", result.stdout)
            groups = json.loads(result.stdout)["groups"]
            self.assertEqual(len(groups), 5)
            self.assertEqual(groups[0]["rate"], 1 / 5)
            self.assertEqual(groups[0]["metric"], "wer")
            self.assertEqual(groups[0]["audio_seconds"], 2)
            self.assertGreater(groups[1]["real_time_factor"], 0)
            self.assertEqual(groups[1]["metric"], "cer")
            self.assertEqual(groups[1]["rate"], 1 / 2)
            manifest.write_text(json.dumps([rows[2]]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Mandarin"):
                run_manifest(manifest)
            for invalid in [[], {}, [None], [{}], [dict(row, language="fr")]]:
                manifest.write_text(json.dumps(invalid), encoding="utf-8")
                with self.assertRaises(ValueError):
                    run_manifest(manifest)


class CodeSwitchedAndHoldoutTests(unittest.TestCase):
    def test_mixed_normalization_cjk_ascii_fullwidth_contractions_and_punctuation(self):
        self.assertEqual(
            normalize_mixed_tokens("请打开 Open Local Voice v2 测试 16 kHz"),
            ["请", "打", "开", "open", "local", "voice", "v2", "测", "试", "16", "khz"],
        )
        # Fullwidth ASCII alphanumeric -> halfwidth + lowercase, curly/fullwidth apostrophes,
        # punctuation/whitespace stripped.
        self.assertEqual(
            normalize_mixed_tokens("Ｄｏｎ\u2019ｔ　ｓｔｏｐ！请用Ｖ２测试１６ｋＨｚ，'ＡＢＣ１２３'。"),
            ["don't", "stop", "请", "用", "v2", "测", "试", "16khz", "abc123"],
        )
        # Adjacent CJK and ASCII without spaces
        self.assertEqual(
            normalize_mixed_tokens("我don't用v2版本测试16kHz"),
            ["我", "don't", "用", "v2", "版", "本", "测", "试", "16khz"],
        )
        # Punctuation and whitespace only
        self.assertEqual(normalize_mixed_tokens("  ，，！！... --- '' "), [])
        # Pure English matches normalize_english_words; pure Chinese matches normalize_chinese_chars
        en_sample = "Don't stop, go forward 10 meters!"
        self.assertEqual(normalize_mixed_tokens(en_sample), normalize_english_words(en_sample))
        zh_sample = "你好，世界！今天天气很好。"
        self.assertEqual(normalize_mixed_tokens(zh_sample), normalize_chinese_chars(zh_sample))

    def test_mixed_error_rate_exact_sdi_and_corpus(self):
        ref = "请打开 Open Local Voice v2 测试 16 kHz"
        exact = mixed_error_rate(ref, "请打开 open local voice Ｖ２，测试 １６ kHz！")
        self.assertEqual(exact.rate, 0.0)
        self.assertEqual((exact.substitutions, exact.deletions, exact.insertions), (0, 0, 0))
        self.assertEqual(exact.reference_length, 11)

        # 1 substitution (voice -> boys), 1 deletion (v2), 1 insertion (啊)
        diff = mixed_error_rate(ref, "请打开 Open Local Boys 测试 16 kHz 啊")
        self.assertEqual((diff.substitutions, diff.deletions, diff.insertions), (1, 1, 1))
        self.assertEqual(diff.reference_length, 11)
        self.assertEqual(diff.hypothesis_length, 11)
        self.assertAlmostEqual(diff.rate, 3 / 11)

        # Empty reference edge cases
        self.assertEqual(mixed_error_rate("", "  ，。 ").rate, 0.0)
        spurious = mixed_error_rate("", "啊 hello")
        self.assertEqual(spurious.rate, 1.0)
        self.assertEqual(spurious.insertions, 2)

        # Micro-averaged corpus MER
        corpus = corpus_mixed_error_rate(
            [
                ("请打开 v2", "请打开 v2"),  # 0/4
                (ref, "请打开 Open Local Boys 测试 16 kHz 啊"),  # 3/11
            ]
        )
        self.assertEqual(corpus.reference_length, 15)
        self.assertEqual((corpus.substitutions, corpus.deletions, corpus.insertions), (1, 1, 1))
        self.assertAlmostEqual(corpus.rate, 3 / 15)

    def test_proper_noun_recall_and_corpus(self):
        res = proper_noun_recall(
            ["Open Local Voice", "PocketSphinx", "林志明", "16 kHz"],
            "请用 Ｏｐｅｎ　Ｌｏｃａｌ　Ｖｏｉｃｅ 和 林志明 测试 １６ kHz！",
            language="zh-en",
        )
        self.assertEqual(res.matched, 3)
        self.assertEqual(res.total, 4)
        self.assertAlmostEqual(res.recall, 0.75)

        # Multiplicity check: 2 occurrences required, only 1 present
        dup = proper_noun_recall(["Alice", "Alice"], "Alice arrived today", language="en")
        self.assertEqual((dup.matched, dup.total), (1, 2))
        self.assertAlmostEqual(dup.recall, 0.5)

        # Empty proper noun list (vacuous recall = 1.0)
        empty = proper_noun_recall([], "anything here", language="en")
        self.assertEqual((empty.matched, empty.total), (0, 0))
        self.assertEqual(empty.recall, 1.0)

        # Corpus micro-averaging across utterances including one with no nouns
        corpus = corpus_proper_noun_recall(
            [
                (["Open Local Voice", "PocketSphinx"], "open local voice"),
                ([], "quiet silence"),
                (["林志明", "杭州"], "林志明去了杭州"),
            ],
            language="zh-en",
        )
        self.assertEqual((corpus.matched, corpus.total), (3, 4))
        self.assertAlmostEqual(corpus.recall, 0.75)

    def test_false_insertion_metrics_and_silence_hallucination(self):
        res = false_insertion_metrics(
            [
                ("go forward ten meters", "um go forward ten meters"),  # 1 ins / 4 ref
                ("hello world", "hello world"),  # 0 ins / 2 ref
                ("", ""),  # silence, clean
                ("", "uh huh"),  # silence hallucination: 2 ins
                ("   ", "yeah"),  # silence hallucination: 1 ins
                ("", ""),  # silence, clean
            ],
            language="en",
        )
        self.assertEqual(res.total_insertions, 4)
        self.assertEqual(res.total_reference_tokens, 6)
        self.assertEqual(res.total_hypothesis_tokens, 10)
        self.assertAlmostEqual(res.false_insertion_rate, 4 / 6)
        self.assertEqual(res.silence_clips, 4)
        self.assertEqual(res.silence_hallucination_clips, 2)
        self.assertEqual(res.silence_hallucination_insertions, 3)
        self.assertAlmostEqual(res.silence_hallucination_rate, 0.5)

        # All-silence clean corpus
        clean = false_insertion_metrics([("", ""), ("，。", " ")], language="zh-en")
        self.assertEqual(clean.total_insertions, 0)
        self.assertEqual(clean.false_insertion_rate, 0.0)
        self.assertEqual(clean.silence_clips, 2)
        self.assertEqual(clean.silence_hallucination_rate, 0.0)

    def test_build_synthetic_holdout_stratification_determinism_and_valid_wavs(self):
        clips_a = build_synthetic_holdout()
        clips_b = build_synthetic_holdout(seed=DEFAULT_HOLDOUT_SEED)
        self.assertEqual(DEFAULT_HOLDOUT_SEED, 20260401)
        self.assertGreaterEqual(len(clips_a), 150)
        self.assertEqual(
            [(c.clip_id, c.language, c.category, c.reference, c.proper_nouns, c.wav_sha256) for c in clips_a],
            [(c.clip_id, c.language, c.category, c.reference, c.proper_nouns, c.wav_sha256) for c in clips_b],
        )

        by_lang_cat: dict[tuple[str, str], int] = {}
        lang_counts: dict[str, int] = {}
        for clip in clips_a:
            self.assertEqual(clip.sample_origin, "synthetic")
            self.assertIn(clip.language, HOLDOUT_LANGUAGES)
            self.assertIn(clip.category, HOLDOUT_CATEGORIES)
            lang_counts[clip.language] = lang_counts.get(clip.language, 0) + 1
            by_lang_cat[(clip.language, clip.category)] = by_lang_cat.get((clip.language, clip.category), 0) + 1
            if clip.category == "silence":
                self.assertEqual(clip.reference, "")
            # Every clip must have valid 16 kHz mono 16-bit PCM WAV bytes accepted by local_voice
            with wave.open(io.BytesIO(clip.wav_bytes), "rb") as wf:
                self.assertEqual(wf.getnchannels(), 1)
                self.assertEqual(wf.getsampwidth(), 2)
                self.assertEqual(wf.getframerate(), 16000)
                self.assertGreater(wf.getnframes(), 0)
            pcm = local_voice._read_wav(io.BytesIO(clip.wav_bytes))
            self.assertGreater(len(pcm), 0)
            self.assertEqual(len(pcm) % 2, 0)

        for lang in HOLDOUT_LANGUAGES:
            self.assertGreaterEqual(lang_counts[lang], 50)
            for cat in HOLDOUT_CATEGORIES:
                self.assertEqual(by_lang_cat[(lang, cat)], 10)

    def test_run_holdout_evaluation_metrics_gate_and_real_asr_separation(self):
        report = run_holdout_evaluation()
        self.assertEqual(report["sample_origin"], "synthetic")
        self.assertEqual(report["seed"], DEFAULT_HOLDOUT_SEED)

        # Strict separation between synthetic pipeline evaluation and real ASR
        self.assertIn("event_pipeline_synthetic", report)
        self.assertIn("real_asr", report)
        self.assertEqual(report["real_asr"]["status"], "unverified_locally")
        self.assertTrue(report["real_asr"]["reason"])

        syn = report["event_pipeline_synthetic"]
        self.assertEqual(syn["dataset"]["sample_origin"], "synthetic")
        self.assertEqual(syn["dataset"]["total_clips"], 150)
        for lang, expected_metric in [("en", "wer"), ("zh", "cer"), ("zh-en", "mer")]:
            self.assertEqual(syn["dataset"]["per_language_counts"][lang], 50)
            base_lang = syn["baseline"]["languages"][lang]
            cand_lang = syn["candidate"]["languages"][lang]
            self.assertEqual(base_lang["metric"], expected_metric)
            self.assertEqual(cand_lang["metric"], expected_metric)
            self.assertIn("proper_noun_recall", base_lang)
            self.assertIn("false_insertions", base_lang)
            self.assertIn("proper_noun_recall", cand_lang)
            self.assertIn("false_insertions", cand_lang)
            self.assertGreater(cand_lang["error_rate"]["rate"], 0.0)
            self.assertLess(cand_lang["error_rate"]["rate"], base_lang["error_rate"]["rate"])

        # Candidate improves proper-noun recall and reduces silence hallucination
        self.assertGreater(
            syn["candidate"]["overall"]["proper_noun_recall"]["recall"],
            syn["baseline"]["overall"]["proper_noun_recall"]["recall"],
        )
        self.assertLess(
            syn["candidate"]["overall"]["false_insertions"]["silence_hallucination_rate"],
            syn["baseline"]["overall"]["false_insertions"]["silence_hallucination_rate"],
        )

        gate = syn["comparison_gate"]
        self.assertTrue(gate["passed"])
        self.assertGreaterEqual(gate["worst_relative_reduction"], 0.15)
        for delta in gate["other_language_absolute_deltas"].values():
            self.assertLessEqual(delta, 0.01)

        # Direct comparison gate boundary tests (pass & fail cases)
        passing = evaluate_comparison_gate(
            {"en": 0.12, "zh": 0.10, "zh-en": 0.25},
            {"en": 0.129, "zh": 0.095, "zh-en": 0.20},
        )
        self.assertTrue(passing["passed"])
        self.assertEqual(passing["worst_language"], "zh-en")

        fail_rel = evaluate_comparison_gate(
            {"en": 0.12, "zh": 0.10, "zh-en": 0.25},
            {"en": 0.11, "zh": 0.09, "zh-en": 0.22},  # 12% < 15%
        )
        self.assertFalse(fail_rel["passed"])
        self.assertFalse(fail_rel["worst_group_passed"])

        fail_deg = evaluate_comparison_gate(
            {"en": 0.12, "zh": 0.10, "zh-en": 0.25},
            {"en": 0.135, "zh": 0.10, "zh-en": 0.15},  # +1.5pp > 1pp
        )
        self.assertFalse(fail_deg["passed"])
        self.assertFalse(fail_deg["other_groups_passed"])

    def test_manifest_extended_zh_en_origin_proper_nouns_category_and_privacy(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with wave.open(str(root / "clip.wav"), "wb") as audio:
                audio.setparams((1, 2, 16000, 0, "NONE", ""))
                audio.writeframes(bytes(16000))  # 0.5 s
            (root / "mixed_engine.py").write_text(
                """
from types import SimpleNamespace
class Engine:
    def __init__(self, language, model):
        self.language = language
        self.model = model
    def start_utt(self): pass
    def process_raw(self, data, no_search, full_utt): assert full_utt
    def end_utt(self): pass
    def hyp(self):
        if self.model == "silent-hallucinator":
            return SimpleNamespace(hypstr="secret ghost")
        if self.language == "zh-en":
            return SimpleNamespace(hypstr="请打开 Open Local Voice 测试 16 kHz")
        return SimpleNamespace(hypstr="PrivateBrand ok")
""",
                encoding="utf-8",
            )
            manifest = root / "extended.json"
            rows = [
                {
                    "wav": "clip.wav",
                    "language": "zh-en",
                    "device": "laptop",
                    "noise": "quiet",
                    "model": "bilingual-v1",
                    "reference": "请打开 Open Local Voice v2 测试 16 kHz",
                    "sample_origin": "real",
                    "proper_nouns": ["Open Local Voice", "PrivateSecretNoun"],
                    "category": "names",
                },
                {
                    "wav": "clip.wav",
                    "language": "zh-en",
                    "device": "laptop",
                    "noise": "quiet",
                    "model": "silent-hallucinator",
                    "reference": "",
                    "sample_origin": "synthetic",
                    "category": "silence",
                },
                {
                    # Legacy 6-field row without optional fields
                    "wav": "clip.wav",
                    "language": "en",
                    "device": "phone",
                    "noise": "quiet",
                    "model": "test-v1",
                    "reference": "PrivateBrand ok",
                },
            ]
            manifest.write_text(json.dumps(rows), encoding="utf-8")
            result = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "bench_wer_cer.py"),
                    "--manifest",
                    str(manifest),
                    "--json",
                    "--recognizer",
                    "mixed_engine:Engine",
                ],
                cwd=tmp,
                env={**os.environ, "PYTHONPATH": tmp},
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            # Raw transcripts, references, and proper nouns MUST NOT leak into output
            for forbidden in ("Open Local Voice", "PrivateSecretNoun", "PrivateBrand", "secret ghost", "请打开"):
                self.assertNotIn(forbidden, result.stdout)

            groups = json.loads(result.stdout)["groups"]
            self.assertEqual(len(groups), 3)

            g_real = groups[0]
            self.assertEqual(g_real["language"], "zh-en")
            self.assertEqual(g_real["metric"], "mer")
            self.assertEqual(g_real["sample_origin"], "real")
            self.assertAlmostEqual(g_real["rate"], 1 / 11)
            self.assertEqual(g_real["proper_noun_recall"]["matched"], 1)
            self.assertEqual(g_real["proper_noun_recall"]["total"], 2)
            self.assertAlmostEqual(g_real["proper_noun_recall"]["recall"], 0.5)
            self.assertIn("names", g_real["by_category"])

            g_syn = groups[1]
            self.assertEqual(g_syn["sample_origin"], "synthetic")
            self.assertEqual(g_syn["false_insertions"]["silence_clips"], 1)
            self.assertEqual(g_syn["false_insertions"]["silence_hallucination_clips"], 1)
            self.assertAlmostEqual(g_syn["false_insertions"]["silence_hallucination_rate"], 1.0)

            g_legacy = groups[2]
            self.assertEqual(g_legacy["sample_origin"], "unspecified")
            self.assertNotIn("proper_noun_recall", g_legacy)

            # Default pocketsphinx rejects zh-en with Mandarin error message
            manifest.write_text(json.dumps([rows[0]]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Mandarin"):
                run_manifest(manifest)

            # Invalid optional fields raise ValueError
            base_row = rows[2]
            for bad in (
                dict(base_row, sample_origin="unknown"),
                dict(base_row, proper_nouns="not-a-list"),
                dict(base_row, proper_nouns=[123]),
                dict(base_row, category=""),
            ):
                manifest.write_text(json.dumps([bad]), encoding="utf-8")
                with self.assertRaises(ValueError):
                    run_manifest(manifest, factory=lambda _l, _m: None)  # type: ignore[arg-type]


class LatencyAndStressSuiteTests(unittest.TestCase):
    def test_run_latency_benchmark_interleaved_cold_warm_and_exploratory_flag(self):
        report = run_latency_benchmark(trials=2, warmup=1, duration_seconds=0.1)
        self.assertTrue(report["exploratory"])
        self.assertEqual(report["trials"], 2)
        self.assertEqual(report["warmup"], 1)
        self.assertTrue(report["interleaved"])
        self.assertEqual(report["sample_origin"], "synthetic")

        for state in ("cold", "warm"):
            block = report[state]
            for metric in ("first_voiced_to_first_text_ms", "stop_to_final_ms", "real_time_factor"):
                self.assertIn(metric, block)
                self.assertIn("median", block[metric])
                self.assertIn("p95", block[metric])
                self.assertGreaterEqual(block[metric]["median"], 0.0)
                self.assertGreaterEqual(block[metric]["p95"], block[metric]["median"])

        self.assertTrue(report["warm_budgets"]["first_voiced_to_first_text_ms"]["within_budget"])
        self.assertTrue(report["warm_budgets"]["stop_to_final_ms"]["within_budget"])
        self.assertTrue(report["warm_budgets"]["real_time_factor"]["within_budget"])
        self.assertGreater(report["tracemalloc_peak_kib"], 0)
        self.assertGreater(report["process_max_rss_kib"], 0)
        self.assertGreater(report["artifact_bytes"]["local_voice.py"], 0)

        with self.assertRaises(ValueError):
            run_latency_benchmark(trials=0, warmup=1)
        with self.assertRaises(ValueError):
            run_latency_benchmark(trials=2, warmup=-1)

    def test_run_lifecycle_stress_small_fast_all_modes_zero_leaks(self):
        report = run_lifecycle_stress(cycles=20, seed=42)
        self.assertTrue(report["passed"])
        self.assertEqual(report["cycles"], 20)
        self.assertEqual(report["leaked_sessions"], 0)
        self.assertEqual(report["duplicate_terminal_commits"], 0)
        self.assertEqual(report["duplicate_release_calls"], 0)
        self.assertEqual(report["gc_surviving_session_refs"], 0)
        self.assertEqual(report["gc_surviving_recognizer_refs"], 0)
        self.assertGreater(report["peak_queued_bytes"], 0)
        self.assertIsInstance(report["rss_delta_kib"], int)
        for mode in ("complete", "cancel", "revoke", "fault_process", "fault_start"):
            self.assertGreater(report["mode_counts"][mode], 0)

    def test_run_30min_segmented_replay_small_fast_and_cap_enforcement(self):
        report = run_30min_segmented_replay(total_seconds=4, segment_seconds=2, max_buffered_bytes=4096)
        self.assertTrue(report["passed"])
        self.assertEqual(report["segments"], 2)
        self.assertEqual(report["total_bytes"], 4 * local_voice.SAMPLE_RATE * local_voice.SAMPLE_WIDTH)
        self.assertTrue(report["sha256_verified"])
        self.assertLessEqual(report["peak_queued_bytes"], 4096)
        self.assertGreater(report["peak_queued_bytes"], 0)
        self.assertEqual(report["duplicate_terminal_commits"], 0)
        self.assertEqual(report["leaked_sessions"], 0)
        self.assertEqual(report["gc_surviving_session_refs"], 0)
        self.assertGreaterEqual(report["cpu_user_ms"], 0.0)
        self.assertGreaterEqual(report["cpu_sys_ms"], 0.0)
        self.assertIn(report["rapl_energy"]["status"], ("available", "unavailable"))
        self.assertGreater(report["tracemalloc_peak_kib"], 0)

        # Must strictly obey MAX_CLIP_BYTES (never relax 300s / 9,600,000 byte limit)
        with self.assertRaises(ValueError):
            run_30min_segmented_replay(total_seconds=602, segment_seconds=301)

    def test_new_cli_flags_holdout_latency_lifecycle(self):
        holdout_proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "bench_wer_cer.py"), "--holdout", "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(holdout_proc.returncode, 0, holdout_proc.stderr)
        holdout_data = json.loads(holdout_proc.stdout)
        self.assertEqual(holdout_data["real_asr"]["status"], "unverified_locally")
        self.assertTrue(holdout_data["event_pipeline_synthetic"]["comparison_gate"]["passed"])

        lifecycle_proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "bench_wer_cer.py"), "--stress-lifecycle", "--cycles", "15", "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(lifecycle_proc.returncode, 0, lifecycle_proc.stderr)
        lifecycle_data = json.loads(lifecycle_proc.stdout)
        self.assertTrue(lifecycle_data["passed"])
        self.assertEqual(lifecycle_data["cycles"], 15)

        latency_proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "bench_wer_cer.py"), "--latency", "--trials", "1", "--warmup", "0", "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(latency_proc.returncode, 0, latency_proc.stderr)
        latency_data = json.loads(latency_proc.stdout)
        self.assertTrue(latency_data["exploratory"])
        self.assertEqual(latency_data["trials"], 1)
        self.assertEqual(latency_data["warmup"], 0)


if __name__ == "__main__":
    unittest.main()
