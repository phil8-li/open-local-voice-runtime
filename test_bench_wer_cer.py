import io
import itertools
import json
import os
import random
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import wave
from unittest.mock import patch
from pathlib import Path
import subprocess
import sys
import unittest

from bench_long_audio import CommitLedger, score
import local_voice
from bench_wer_cer import (
    DEFAULT_HOLDOUT_SEED,
    HOLDOUT_CATEGORIES,
    HOLDOUT_LANGUAGES,
    _compute_rapl_energy_delta,
    _pcm_chunks,
    align_edit_ops,
    apply_hotword_biasing,
    build_synthetic_holdout,
    character_error_rate,
    compute_pcm_rms,
    corpus_cer,
    corpus_mixed_error_rate,
    corpus_proper_noun_recall,
    corpus_wer,
    entity_hits,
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
    word_error_rate,
)

REPO_ROOT = Path(__file__).resolve().parent


def bounds(start, end):
    return SimpleNamespace(start_sample=start, end_sample=end)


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

    def test_mer_and_strict_labeled_occurrences(self):
        self.assertEqual(normalize_mixed_tokens("确认确认 ＡＰＩ Don’t STOP １２８０元。"),
                         ['确', '认', '确', '认', 'api', "don't", 'stop', '1280', '元'])
        result = mixed_error_rate('确认 API check check', '确认 api check')
        self.assertEqual((result.reference_length, result.deletions, result.rate), (5, 1, .2))
        self.assertEqual(entity_hits(['Lin', 'Lin', '1280', '林婉清'], 'lin link 12800 林婉清'), (2, 4))
        self.assertEqual(entity_hits(['$49.99'], '$49 99'), (0, 1))
        self.assertEqual(entity_hits(['$49.99'], '＄４９.９９'), (1, 1))
        self.assertEqual(entity_hits(['确认确认'] * 2, '确认确认确认'), (1, 2))
        with self.assertRaises(ValueError):
            entity_hits([''], 'hello')

    def test_commit_ledger_and_speech_metrics_are_independent(self):
        a = dict(lang='en', speaker='A', noise='clean', start_sample=0, end_sample=16000,
                 text='check check', proper_nouns=[], numbers=[], role='body')
        b = dict(a, lang='mixed', noise='pink15', start_sample=640000, end_sample=656000,
                 text='林 API', proper_nouns=['API'], role='final')
        rows = [a, b]
        ledger = CommitLedger(rows)

        def word(t, s):
            return SimpleNamespace(start_sample=t, end_sample=t + 80, text=s)

        def commit(i, start, end, *words):
            ledger.accept(SimpleNamespace(segment_index=i, start_sample=start, end_sample=end,
                                          words=words, text=''.join(w.text for w in words)))
        commit(0, 0, 640000, word(4000, 'check'), word(480000, 'extra'))
        commit(1, 640000, 656000, word(640000, '林'), word(645000, ' api'))
        outcome = SimpleNamespace(state='completed', gaps=[], segment_index=2, input_range=bounds(0, 656000),
                                  confirmed_range=bounds(0, 656000),
                                  pending_tail_range=bounds(656000, 656000))
        self.assertTrue(ledger.report(656000, outcome)['complete'])
        self.assertIsNone(ledger.text)
        groups = score(rows, ledger.hypotheses, 656000, ledger.seams)
        self.assertEqual(groups['wer/start']['deletions'], 1)
        self.assertEqual(groups['mer/seam±5s']['insertions'], 1)
        self.assertEqual(groups['mer/noise:pink15']['proper_noun_recall'], 1.0)
        self.assertNotIn('check', json.dumps(groups))
        outcome.state = 'failed'
        self.assertFalse(ledger.report(656000, outcome)['complete'])
        outcome.state = 'completed'
        ledger = CommitLedger(rows)
        commit(0, 20, 640020)
        commit(1, 640000, 655990)
        report = ledger.report(656000, outcome)
        self.assertFalse(report['complete'])
        self.assertEqual((report['gap_samples'], report['overlap_samples'],
                          report['missing_tail_samples']), (20, 20, 10))
        with self.assertRaisesRegex(ValueError, 'index'):
            commit(1, 640000, 655990)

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

    def test_long_manifest_mer_and_partial_rejection(self):
        from local_voice import TimedWord

        class Engine:
            def recognize(self, pcm, *, initial_prompt):
                return [TimedWord(0, 160, '你好 API')]

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with wave.open(str(root / 'long.wav'), 'wb') as audio:
                audio.setparams((1, 2, 16000, 0, 'NONE', ''))
                audio.writeframesraw(b'\x00\x01' * 16000)
                for _ in range(300):
                    audio.writeframesraw(bytes(32000))
            manifest = root / 'cases.json'
            manifest.write_text(json.dumps([dict(wav='long.wav', language='mixed', device='test',
                                                 noise='quiet', model='fake', reference='你好 API')]))
            report = run_manifest(manifest, lambda *_: Engine(), long_audio=True)
            group, = report['groups']
            self.assertEqual((group['metric'], group['rate'], group['audio_seconds']), ('mer', 0, 301))
            self.assertNotIn('API', json.dumps(report))
            with patch.object(Engine, 'recognize', side_effect=TimeoutError()):
                with self.assertRaisesRegex(ValueError, 'partial'):
                    run_manifest(manifest, lambda *_: Engine(), long_audio=True)
            with self.assertRaisesRegex(ValueError, 'segment recognizer'):
                run_manifest(manifest, lambda *_: None, long_audio=True)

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

        # Candidate pipeline uses real RMS VAD gating + real hotword lexicon biasing
        self.assertGreater(syn["candidate"]["rms_vad_threshold"], 0.0)
        self.assertGreater(syn["candidate"]["hotwords_applied_count"], 0)
        self.assertEqual(syn["baseline"]["silence_suppressed_clips"], 0)
        self.assertGreater(syn["candidate"]["silence_suppressed_clips"], 0)

    def test_holdout_non_tautological_rms_vad_and_hotword_biasing(self):
        # 1. Real PCM RMS computation distinguishes silence from voiced waveforms
        silent_pcm = bytes(3200)
        voiced_pcm = b"\x00\x20" * 1600  # amplitude 8192
        self.assertEqual(compute_pcm_rms(silent_pcm), 0.0)
        self.assertAlmostEqual(compute_pcm_rms(voiced_pcm), 8192.0)

        # Verify holdout WAVs themselves have genuinely low RMS on silence vs high RMS on speech
        clips = build_synthetic_holdout()
        silence_rms = [
            compute_pcm_rms(local_voice._read_wav(io.BytesIO(c.wav_bytes)))
            for c in clips if c.category == "silence"
        ]
        speech_rms = [
            compute_pcm_rms(local_voice._read_wav(io.BytesIO(c.wav_bytes)))
            for c in clips if c.category == "names"
        ]
        self.assertLess(max(silence_rms), 10.0)
        self.assertGreater(min(speech_rms), 1500.0)

        # 2. Hotword lexicon biasing genuinely improves noisy hypotheses without seeing reference
        lexicon = ["Open Local Voice", "PocketSphinx", "林志明", "v2", "kHz"]
        raw_mixed = "请打开 open local boys v 2 测试 16 k h z"
        biased_mixed = apply_hotword_biasing(raw_mixed, lexicon, language="zh-en")
        self.assertEqual(
            normalize_mixed_tokens(biased_mixed),
            normalize_mixed_tokens("请打开 Open Local Voice v2 测试 16 kHz"),
        )
        raw_zh = "林智明用 pocket sinks 跑离线模型"
        biased_zh = apply_hotword_biasing(raw_zh, lexicon, language="zh-en")
        self.assertEqual(
            normalize_mixed_tokens(biased_zh),
            normalize_mixed_tokens("林志明用 PocketSphinx 跑离线模型"),
        )
        # Unrelated utterance without lexicon matches stays untouched
        unrelated = "schedule the root review for tuesday morning"
        self.assertEqual(apply_hotword_biasing(unrelated, lexicon, language="en"), unrelated)

    def test_manifest_extended_zh_en_origin_proper_nouns_category_and_privacy(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            secret_wav_name = "secret_clip_audio.wav"
            with wave.open(str(root / secret_wav_name), "wb") as audio:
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
                    "wav": secret_wav_name,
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
                    "wav": secret_wav_name,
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
                    "wav": secret_wav_name,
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
            # Raw transcripts, references, proper nouns, AND wav paths MUST NOT leak into output
            for forbidden in (
                secret_wav_name,
                "Open Local Voice",
                "PrivateSecretNoun",
                "PrivateBrand",
                "secret ghost",
                "请打开",
            ):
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

            # Missing or corrupt WAV errors MUST NOT leak secret wav path
            class _NoopEngine:
                def start_utt(self): pass
                def process_raw(self, data, no_search, full_utt): pass
                def end_utt(self): pass
                def hyp(self): return None

            missing_wav = "secret_missing_recording.wav"
            manifest.write_text(json.dumps([dict(rows[2], wav=missing_wav)]), encoding="utf-8")
            with self.assertRaises(OSError) as missing_ctx:
                run_manifest(manifest, factory=lambda _l, _m: _NoopEngine())
            self.assertNotIn(missing_wav, str(missing_ctx.exception))

            corrupt_wav = "secret_corrupt_recording.wav"
            (root / corrupt_wav).write_bytes(b"NOT_A_WAV")
            manifest.write_text(json.dumps([dict(rows[2], wav=corrupt_wav)]), encoding="utf-8")
            with self.assertRaises(ValueError) as corrupt_ctx:
                run_manifest(manifest, factory=lambda _l, _m: _NoopEngine())
            self.assertNotIn(corrupt_wav, str(corrupt_ctx.exception))

            # Invalid optional fields raise ValueError without leaking secret values
            base_row = rows[2]
            for bad, secret_token in (
                (dict(base_row, sample_origin="secret_origin"), "secret_origin"),
                (dict(base_row, proper_nouns="secret_noun_str"), "secret_noun_str"),
                (dict(base_row, proper_nouns=[123]), "PrivateBrand"),
                (dict(base_row, category=""), "PrivateBrand"),
            ):
                manifest.write_text(json.dumps([bad]), encoding="utf-8")
                with self.assertRaises(ValueError) as bad_ctx:
                    run_manifest(manifest, factory=lambda _l, _m: None)  # type: ignore[arg-type]
                self.assertNotIn(secret_token, str(bad_ctx.exception))

            # Factory ValueError and hyp() ValueError MUST be scrubbed (zero secret leak)
            manifest.write_text(json.dumps([base_row]), encoding="utf-8")

            def _bad_factory(_lang, _model):
                raise ValueError("secret-factory-marker")

            with self.assertRaises(RuntimeError) as fac_ctx:
                run_manifest(manifest, factory=_bad_factory)
            self.assertNotIn("secret-factory-marker", str(fac_ctx.exception))
            self.assertIn("manifest index 0", str(fac_ctx.exception))

            class _ValueErrorHypEngine(_NoopEngine):
                def hyp(self):
                    raise ValueError("secret-hyp-marker")

            with self.assertRaises(RuntimeError) as hyp_ctx:
                run_manifest(manifest, factory=lambda _l, _m: _ValueErrorHypEngine())
            self.assertNotIn("secret-hyp-marker", str(hyp_ctx.exception))
            self.assertIn("manifest index 0", str(hyp_ctx.exception))


class LatencyAndStressSuiteTests(unittest.TestCase):
    def test_run_latency_benchmark_interleaved_cold_warm_and_exploratory_flag(self):
        report = run_latency_benchmark(trials=2, warmup=1, duration_seconds=0.1)
        self.assertTrue(report["exploratory"])
        self.assertEqual(report["trials"], 2)
        self.assertEqual(report["warmup"], 1)
        self.assertTrue(report["interleaved"])
        self.assertEqual(report["sample_origin"], "synthetic")
        self.assertEqual(
            report["measurement_boundary"],
            "in_process_event_callbacks_excluding_subprocess_teardown",
        )
        self.assertTrue(report["event_callbacks_verified"])

        # Assert structural, non-negative, and monotonic invariants (never flaky wall-clock ceilings)
        for state in ("cold", "warm"):
            block = report[state]
            for metric in ("first_voiced_to_first_text_ms", "stop_to_final_ms", "real_time_factor"):
                self.assertIn(metric, block)
                stats = block[metric]
                for key in ("min", "median", "p95", "max"):
                    self.assertIn(key, stats)
                    self.assertGreaterEqual(stats[key], 0.0)
                self.assertLessEqual(stats["min"], stats["median"])
                self.assertLessEqual(stats["median"], stats["p95"])
                self.assertLessEqual(stats["p95"], stats["max"])

        expected_targets = {
            "first_voiced_to_first_text_ms": 500.0,
            "stop_to_final_ms": 800.0,
            "real_time_factor": 0.7,
        }
        for metric, target in expected_targets.items():
            budget = report["warm_budgets"][metric]
            self.assertEqual(budget["target_max"], target)
            self.assertIsInstance(budget["within_budget"], bool)
            self.assertEqual(budget["within_budget"], budget["warm_p95"] <= target)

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
        self.assertEqual(report["duplicate_final_commits"], 0)
        self.assertEqual(report["unexpected_abort_commits"], 0)
        self.assertEqual(report["total_final_transcript_events"], report["mode_counts"]["complete"])
        self.assertEqual(report["total_confirmed_commits"], report["mode_counts"]["complete"])
        self.assertEqual(report["gc_surviving_session_refs"], 0)
        self.assertEqual(report["gc_surviving_recognizer_refs"], 0)
        self.assertGreater(report["peak_queued_bytes"], 0)
        self.assertIsInstance(report["rss_delta_kib"], int)
        for mode in ("complete", "cancel", "revoke", "fault_process", "fault_start"):
            self.assertGreater(report["mode_counts"][mode], 0)

    def test_rapl_energy_wraparound_and_unavailable_handling(self):
        normal = _compute_rapl_energy_delta(1000, 1500, 10000)
        self.assertEqual(normal["status"], "available")
        self.assertEqual(normal["energy_uj"], 500)
        self.assertFalse(normal["wrapped"])

        wrapped = _compute_rapl_energy_delta(900, 100, 1000)
        self.assertEqual(wrapped["status"], "available")
        self.assertEqual(wrapped["energy_uj"], 200)
        self.assertTrue(wrapped["wrapped"])

        # Wrap without valid positive max_energy_range_uj MUST return unavailable, never negative
        no_range = _compute_rapl_energy_delta(900, 100, None)
        self.assertEqual(no_range["status"], "unavailable")
        self.assertNotIn("energy_uj", no_range)

        zero_range = _compute_rapl_energy_delta(900, 100, 0)
        self.assertEqual(zero_range["status"], "unavailable")
        self.assertNotIn("energy_uj", zero_range)

        still_neg = _compute_rapl_energy_delta(5000, 100, 1000)
        self.assertEqual(still_neg["status"], "unavailable")
        self.assertNotIn("energy_uj", still_neg)

        unreadable = _compute_rapl_energy_delta(None, None, None)
        self.assertEqual(unreadable["status"], "unavailable")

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
