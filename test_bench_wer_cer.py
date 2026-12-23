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
from bench_wer_cer import (
    align_edit_ops,
    character_error_rate,
    corpus_cer,
    corpus_wer,
    entity_hits,
    mixed_error_rate,
    normalize_mixed_tokens,
    normalize_chinese_chars,
    normalize_english_words,
    run_synthetic_benchmark,
    run_manifest,
    _pcm_chunks,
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


if __name__ == "__main__":
    unittest.main()
