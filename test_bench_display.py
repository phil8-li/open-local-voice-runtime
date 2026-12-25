"""The metrics of bench_display.py must not be fooled. Each broken formatter here is caught by the number that is meant for it."""
from __future__ import annotations

from argparse import Namespace
from dataclasses import replace
import json
import unittest

from bench_display import CORPUS, evaluate, separators, splits, stream, streamed
from local_voice_runtime import DisplayAmbiguity, format_transcript_display
from local_voice_runtime.display import DisplayRange


def respaced(shown, separate):
    """The same segments with the separators that separate(before, after, now) chooses, and offsets that fit them."""
    spans, text = [], ""
    for i, span in enumerate(shown.spans):
        piece = shown.raw_text[span.raw.start:span.raw.end]
        if piece and text:
            text += separate(text, piece, shown.display_text[shown.spans[i - 1].display.end:span.display.start])
        spans.append(replace(span, display=DisplayRange(len(text), len(text) + len(piece))))
        text += piece
    return replace(shown, display_text=text, spans=tuple(spans), ambiguities=())


def merge_all(segments, **options):
    return respaced(format_transcript_display(segments, **options), lambda a, b, now: "")


def split_all(segments, **options):
    return respaced(format_transcript_display(segments, **options), lambda a, b, now: " ")


def no_flags(segments, **options):
    return replace(format_transcript_display(segments, **options), ambiguities=())


def flag_all(segments, **options):
    """Calls everything open, to have no wrong answer."""
    shown = format_transcript_display(segments, **options)
    end = DisplayRange(0, len(shown.raw_text)), DisplayRange(0, len(shown.display_text))
    sources = [span for span in shown.spans if span.raw.start < span.raw.end]
    more = DisplayAmbiguity("missing-continuity", *end, tuple(s.index for s in sources), tuple(s.source_segment_id for s in sources),
                            shown.raw_text, shown.display_text, (shown.display_text, shown.raw_text))
    return replace(shown, ambiguities=(more, *shown.ambiguities))


def wrong_digit(segments, **options):
    shown = format_transcript_display(segments, **options)
    return replace(shown, display_text=shown.display_text.replace("3", "8"))


def wrong_offsets(segments, **options):
    shown = format_transcript_display(segments, **options)
    first, *rest = shown.spans
    return replace(shown, spans=(replace(first, display=DisplayRange(first.display.start, first.display.end + 1)), *rest))


class DisplayBenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = json.loads(CORPUS.read_text(encoding="utf-8"))["cases"]
        cls.splits = splits(300)

    def test_the_formatter_meets_every_target(self):
        for cases in (self.cases, self.splits):
            result = evaluate(cases)
            self.assertTrue(result["passed"], result)
            self.assertEqual((result["deterministicAccuracy"], result["ambiguityRecall"], result["failed"]), (1, 1, []))
            self.assertEqual(result["deterministic"] + result["ambiguous"], len(cases))

    def test_a_broken_formatter_is_caught_by_its_own_number(self):
        for formatter, names in (
            (merge_all, ("falseMerge", "wrongNumbers", "ambiguityMisrewritten")), (split_all, ("falseSplit", "wrongNumbers")),
            (no_flags, ("missedAmbiguity",)), (flag_all, ("overFlagged",)), (wrong_offsets, ("offsetMismatch",)),
            (wrong_digit, ("wrongNumbers", "changedCharacters", "ambiguityMisrewritten")),
        ):
            for cases in (self.cases, self.splits):
                with self.subTest(formatter.__name__):
                    result = evaluate(cases, formatter)
                    self.assertEqual([name for name in names if not result[name]], [])
                    self.assertTrue(result["failed"])
                    self.assertEqual(result["passed"], formatter is no_flags)  # Recall is reported and has no target.
                    # What counts as certain is a label, so no formatter can move a case out of its rate.
                    self.assertEqual(result["deterministic"], sum(case["isDeterministic"] for case in cases))
        self.assertEqual(evaluate(self.cases, flag_all)["deterministicAccuracy"], 0)

    def test_a_repeated_commit_is_counted(self):
        result = evaluate(self.cases, stream=lambda case: (streamed(case)[0], 1))
        self.assertEqual((result["duplicateCommits"], result["passed"]), (len(self.cases), False))

    def test_alignment(self):
        self.assertEqual(separators(["a", "", "b", "c"], "a bc"), [" ", ""])
        for bad in ("a b", "a  bc", "abcd", "xbc", " abc", "ab\tc"):
            with self.assertRaises(ValueError):
                separators(["a", "b", "c"], bad)

    def test_a_short_stream(self):
        result = stream(Namespace(hours=1))
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["sample_origin"], "synthetic")
        for name in ("gaps", "forcedCuts", "pausesInNumbers", "errors", "repeatsRefused", "otherRecordingRefused", "ambiguities"):
            self.assertGreater(result[name], 0, name)


if __name__ == "__main__":
    unittest.main()
