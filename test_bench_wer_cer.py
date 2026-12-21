import json
from pathlib import Path
import subprocess
import sys
import unittest

from bench_wer_cer import (
    align_edit_ops,
    character_error_rate,
    corpus_cer,
    corpus_wer,
    normalize_chinese_chars,
    normalize_english_words,
    run_synthetic_benchmark,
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


if __name__ == "__main__":
    unittest.main()
