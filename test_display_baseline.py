"""What joined finals look like today, and the corpus that a display layer is measured with. No audio, no model.

`join_transcript` stays as it is: applications depend on it. These tests record where its text is not what a person
would write, so that a separate display layer has something exact to be compared with.
"""
from __future__ import annotations

from collections import Counter
from itertools import groupby
import json
from pathlib import Path
import random
import re
import unittest

from local_voice_runtime.contracts import (
    SAMPLE_RATE, Commit, EngineInfo, LiveOptions, Recognition, StoredRecording, commit_from_wire, join_transcript, to_wire,
)
from local_voice_runtime.core import Emit, LiveCore, Store, Submit

SEED = 20261225
FRAME = 512
CORPUS = Path(__file__).with_name("fixtures") / "display-eval-corpus.json"

# What each label claims:
#   reproduced-defect    Timed speech without a hole is shown in a form that nobody would write.
#                        The join rule does what it documents, so this is a defect of the display, not of the rule.
#   existing-convention  Documented, or the only safe answer. A display layer must keep it.
#   capability-gap       The runtime has no way to say it: which reading is meant, or that there are two.
#   unverified           No test here can show it: how often a real microphone or engine cuts inside a number.
DEFECTS = {  # Written form: single cuts that break it.
    "3.14": ("3|.14",),
    "A-007": ("A|-007", "A-|007"),
    "12:05": ("12|:05",),
    "1,234.50": ("1|,234.50", "1,234|.50"),
    "2.50%": ("2|.50%", "2.50|%"),
    "第12页": ("第|12页", "第12|页"),
    "一共12件": ("一共|12件", "一共12|件"),
}
OPEN = {  # The other single cuts. A mark at the end of a final can also end a sentence, a list item or a label.
    "3.14": ("3.|14",),
    "12:05": ("12:|05",),
    "1,234.50": ("1,|234.50", "1,234.|50"),
    "2.50%": ("2.|50%",),
}
CONVENTIONS = {
    "今天|，|继续": "今天，继续",
    "3|。|14": "3 。 14",
    "3。14": "3。14",
    "10|-|3": "10 - 3",
    "10 - 3": "10 - 3",
    "03-04": "03-04",
    "Step 3.|Next": "Step 3. Next",
    "12|34": "12 34",
    "第|1|2|章": "第 1 2 章",
    "对|对": "对对",
    "16|kHz": "16 kHz",
}

CATEGORIES = {
    "decimal", "sentence-period", "id-code", "subtraction", "leading-zero-date", "time", "percent", "unit", "counter",
    "adjacent-numbers", "code-switch", "plain-text", "full-width", "emoji-astral", "missing-timestamps", "locale-contrast",
    "evidence", "locale-spacing",
}
KINDS = {
    "missing-continuity", "time-gap-boundary", "numeric-adjacency", "decimal-vs-sentence-period", "id-vs-subtraction",
    "leading-zero-id-or-date", "fullwidth-numeric-punctuation",
}
CASE_KEYS = {
    "id", "category", "mode", "locale", "segments", "expectedDisplay", "expectedRawSegments", "expectedAmbiguities",
    "isDeterministic", "expectedLocatable", "numericTokens",
}
SEGMENT_KEYS = {
    "text", "startSample", "endSample", "continuity", "forced", "kind", "isFinal", "segmentIndex", "revision", "recordingId",
}
NEAR = SAMPLE_RATE * 160 // 1000  # A hole up to this size does not interrupt speech.


def cut(marked: str) -> list[str]:
    return marked.split("|")


def commits(texts, hole=0):
    """Speech commits without word times. A hole is a gap commit, because commits tile the timeline."""
    out, at = [], 0
    for text in texts:
        if out and hole:
            out.append(Commit(at, at + hole, len(out), "gap", reason="paused"))
            at += hole
        out.append(Commit(at, at + SAMPLE_RATE, len(out), "speech", 1, text))
        at += SAMPLE_RATE
    return out


def shown(events) -> str:
    """The join of the command and of LiveSession.text."""
    return join_transcript(c.text for c in events if c.kind == "speech" and c.text)


def solid(text: str) -> str:
    return "".join(text.split())


def minimal(parts: list[str], wanted: str) -> list[str]:
    """Closes cuts as long as the join is still wrong."""
    i = 1
    while i < len(parts):
        fewer = parts[: i - 1] + [parts[i - 1] + parts[i]] + parts[i + 1 :]
        if join_transcript(fewer) != wanted:
            parts, i = fewer, 1
        else:
            i += 1
    return parts


def borders(texts: list[str], display: str) -> list[str]:
    """What stands between two texts. ValueError when the display is not the texts with "" or one space between."""
    out, at = [], 0
    for text in filter(None, texts):
        if at:
            out.append(" " if not display.startswith(text, at) else "")
            at += len(out[-1])
        if not display.startswith(text, at) or out and out[-1] and display[at - 1] != " ":
            raise ValueError("No alignment")
        at += len(text)
    if at != len(display):
        raise ValueError("No alignment")
    return out


class Recorder:
    """Drives LiveCore with given final texts. Each action is answered at once."""

    def __init__(self, texts, options):
        self.core = LiveCore(options, EngineInfo("fake"), FRAME, StoredRecording("r"))
        self.texts, self.jobs, self.stored, self.events = list(texts), [], [], []

    def run(self, actions):
        todo = list(actions)
        while todo:
            action = todo.pop(0)
            if isinstance(action, Submit):
                self.jobs.append(action.job)
                todo += self.core.on_result(action.job, Recognition(self.texts.pop(0)))
            elif isinstance(action, Store):
                self.stored.append(action.commit)
                todo += self.core.on_stored(action.commit.index)
            elif isinstance(action, Emit) and isinstance(action.event, Commit):
                self.events.append(action.event)

    def frames(self, probability, count):
        for _ in range(count):
            self.run(self.core.on_frame(probability, 9000 if probability else 0, FRAME))


class BaselineTests(unittest.TestCase):
    def test_reproduced_defect_timed_speech_without_a_hole(self):
        for wanted, cuts in DEFECTS.items():
            self.assertEqual(shown(commits([wanted])), wanted)  # The same text in one final is right.
            for marked in cuts:
                with self.subTest(marked):
                    events = commits(cut(marked))
                    self.assertTrue(all(a.end_sample == b.start_sample for a, b in zip(events, events[1:])))
                    self.assertEqual(shown(events), marked.replace("|", " "))

    def test_seeded_cuts_shrink_to_exactly_the_known_cuts(self):
        rng, found = random.Random(SEED), {wanted: set() for wanted in DEFECTS}
        for _ in range(1500):
            wanted = rng.choice(list(DEFECTS))
            tokens = re.findall(r"\d+|[A-Za-z]+|.", wanted)
            parts = [tokens[0]]
            for token in tokens[1:]:
                if rng.random() < 0.5:
                    parts.append(token)
                else:
                    parts[-1] += token
            if join_transcript(parts) != wanted:
                found[wanted].add("|".join(minimal(parts, wanted)))
        self.assertEqual(found, {wanted: {*cuts, *OPEN.get(wanted, ())} for wanted, cuts in DEFECTS.items()})

    def test_reproduced_defect_full_width_numbers_become_another_number(self):
        """Full-width digits count as CJK, so two numbers become one. The same two ASCII numbers stay apart."""
        self.assertEqual(shown(commits(["１２", "３４"])), "１２３４")
        self.assertEqual(shown(commits(["12", "34"])), "12 34")

    def test_existing_conventions(self):
        for marked, text in CONVENTIONS.items():
            with self.subTest(marked):
                self.assertEqual(join_transcript(cut(marked)), text)
                self.assertEqual(shown(commits(cut(marked))), text)

    def test_capability_gap_evidence_and_readings_are_lost(self):
        for marked in ("3|.14", "12|:05", "A|-007", "12|34", *(cut for cuts in OPEN.values() for cut in cuts)):
            parts = cut(marked)
            # A pause, a cut and plain strings give one text. Nothing says which of them it was.
            self.assertEqual({join_transcript(parts), shown(commits(parts)), shown(commits(parts, hole=32_000))},
                             {marked.replace("|", " ")})
        # Different finals, one text: a position in it does not lead back to a final.
        self.assertEqual(join_transcript(["3", "."]), join_transcript(["3 ."]))
        # Date or code, decimal or end of a sentence: the result is a string without a remark.
        for text in ("03-04", "3。14"):
            self.assertIs(type(join_transcript([text])), str)

    def test_strings_alone_and_samples_are_two_different_inputs(self):
        timed, holed = commits(["12", ":05"]), commits(["12", ":05"], hole=32_000)
        self.assertEqual([c.kind for c in timed], ["speech", "speech"])
        self.assertEqual([c.kind for c in holed], ["speech", "gap", "speech"])
        self.assertEqual(timed[1].start_sample - timed[0].end_sample, 0)
        self.assertEqual(holed[2].start_sample - holed[0].end_sample, 32_000)

    def test_only_a_forced_cut_puts_speech_next_to_speech(self):
        """With default options, a pause that ends an utterance leaves a silence commit before the next speech."""
        cut_short = Recorder(["3", ".14"], LiveOptions(partials=False, max_utterance_s=1))
        cut_short.frames(0.9, 45)
        cut_short.run(cut_short.core.on_finish())
        self.assertEqual([(c.kind, c.text, c.forced) for c in cut_short.events],
                         [("speech", "3", True), ("speech", ".14", False)])
        self.assertEqual(cut_short.events[0].end_sample, cut_short.events[1].start_sample)
        self.assertEqual(shown(cut_short.events), "3 .14")

        paused = Recorder(["3", ".14"], LiveOptions(partials=False))
        for probability, count in ((0.9, 20), (0.0, 40), (0.9, 20)):
            paused.frames(probability, count)
        paused.run(paused.core.on_finish())
        self.assertEqual([c.kind for c in paused.events], ["speech", "silence", "speech"])
        self.assertEqual(shown(paused.events), "3 .14")

    def test_each_final_is_committed_once(self):
        recorder = Recorder(["对", "对"], LiveOptions(partials=False, max_utterance_s=1))
        recorder.frames(0.9, 45)
        recorder.run(recorder.core.on_finish())
        self.assertEqual(len(recorder.jobs), 2)
        before = recorder.core.commits, recorder.core.confirmed
        for job in recorder.jobs:
            self.assertEqual(recorder.core.on_result(job, Recognition("again")), [])
        for commit in recorder.stored:
            self.assertEqual(recorder.core.on_stored(commit.index), [])
        self.assertEqual((recorder.core.commits, recorder.core.confirmed), before)
        self.assertEqual(recorder.events, recorder.stored)
        self.assertEqual([c.index for c in recorder.events], [0, 1])
        self.assertEqual(shown(recorder.events), "对对")  # Repeated words are speech, and stay.

    def test_missing_word_times_are_absent_and_not_invented(self):
        commit = Commit(0, SAMPLE_RATE, 0, "speech", 1, "圆周率 3.14 🚀")
        self.assertEqual(commit.words, ())
        wire = to_wire(commit, "r")
        self.assertNotIn("words", wire)
        self.assertFalse([key for key in wire if "confidence" in key.lower()])
        self.assertEqual(commit_from_wire(json.loads(json.dumps(wire))), commit)


class CorpusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = CORPUS.read_text(encoding="utf-8")
        cls.document = json.loads(cls.source)
        cls.cases = cls.document["cases"]

    def test_size_and_balance(self):
        self.assertEqual(self.document["schemaVersion"], 1)
        self.assertGreaterEqual(len(self.cases), 220)
        certain = sum(case["isDeterministic"] for case in self.cases)
        self.assertGreaterEqual(certain, 140)
        self.assertGreaterEqual(len(self.cases) - certain, 80)
        count = Counter(case["category"] for case in self.cases)
        self.assertEqual(set(count), CATEGORIES)
        self.assertGreaterEqual(min(count.values()), 10)
        self.assertEqual({a["kind"] for case in self.cases for a in case["expectedAmbiguities"]}, KINDS)

    def test_no_case_is_there_twice(self):
        self.assertEqual([key for key, n in Counter(case["id"] for case in self.cases).items() if n > 1], [])
        inputs = Counter((case["mode"], case["locale"], json.dumps(case["segments"])) for case in self.cases)
        self.assertEqual([key for key, n in inputs.items() if n > 1], [])

    def test_schema(self):
        for case in self.cases:
            with self.subTest(case["id"]):
                self.assertEqual(set(case), CASE_KEYS)
                self.assertRegex(case["id"], rf"^{case['category']}-\d{{3}}$")
                self.assertIn(case["mode"], ("continuous", "string_only", "gapped", "no_timestamps"))
                self.assertIn(case["locale"], ("preserve", "zh", "en"))
                self.assertTrue(case["segments"])
                self.assertTrue(all(set(s) <= SEGMENT_KEYS and isinstance(s["text"], str) for s in case["segments"]))
                self.assertEqual([s["text"] for s in case["segments"]], case["expectedRawSegments"])
                self.assertIs(case["isDeterministic"], not case["expectedAmbiguities"])
                for ambiguity in case["expectedAmbiguities"]:
                    self.assertEqual(set(ambiguity), {"kind", "candidates"})
                    self.assertTrue(ambiguity["candidates"] and all(ambiguity["candidates"]))

    def test_the_evidence_fits_the_mode(self):
        for case in self.cases:
            with self.subTest(case["id"]):
                segments, mode = case["segments"], case["mode"]
                timed = ["startSample" in s and "endSample" in s for s in segments]
                self.assertIs(case["expectedLocatable"], all(timed))
                self.assertEqual(len(set(timed)), 1)
                if timed[0]:
                    self.assertTrue(all(0 <= s["startSample"] < s["endSample"] for s in segments))
                    self.assertTrue(all(a["endSample"] <= b["startSample"] for a, b in zip(segments, segments[1:])))
                found, last = set(), None
                for i, segment in enumerate(segments):
                    if segment.get("kind") in ("silence", "gap"):
                        self.assertEqual(segment["text"], "")
                        found.add("boundary")
                    elif segment["text"]:
                        if last is not None and last == i - 1:
                            before = segments[last]
                            hole = segment["startSample"] - before["endSample"] if timed[0] else None
                            measured = ("boundary" if before.get("forced") is False or (hole or 0) > NEAR
                                        else "continuous" if before.get("forced") or hole is not None else None)
                            self.assertIn(segment.get("continuity"), (None, measured) if measured else (None, "continuous"))
                            found.add(segment.get("continuity") or measured)
                        last = i
                if mode in ("string_only", "no_timestamps"):
                    self.assertLessEqual(found, {None})
                    self.assertFalse(timed[0])
                else:
                    self.assertEqual("boundary" in found, mode == "gapped")
                    self.assertNotIn(None, found)

    def test_an_expected_display_changes_white_space_only(self):
        """So no annotation can hide a changed number, and a lossless layer can reach every one."""
        for case in self.cases:
            with self.subTest(case["id"]):
                text, at = case["expectedDisplay"], 0
                self.assertEqual(solid(text), solid("".join(case["expectedRawSegments"])))
                borders(case["expectedRawSegments"], text)
                if len(case["segments"]) == 1:
                    self.assertEqual(text, case["expectedRawSegments"][0])
                for token in case["numericTokens"]:
                    found = text.find(token, at)
                    self.assertGreaterEqual(found, 0, token)
                    at = found + len(token)
                digits = ["".join(run) for digit, run in groupby(text, str.isdecimal) if digit]
                named = ["".join(run) for token in case["numericTokens"]
                         for digit, run in groupby(token, str.isdecimal) if digit]
                self.assertEqual(named, digits)  # No number of the display is without an annotation.

    def test_commits_carry_every_raw_text_verbatim(self):
        for case in self.cases:
            with self.subTest(case["id"]):
                raw = case["expectedRawSegments"]
                wire = json.loads(json.dumps([to_wire(c, "r") for c in commits(raw)]))
                self.assertEqual([commit_from_wire(line).text for line in wire], raw)

    def test_the_join_of_today_leaves_work_and_passes_the_controls(self):
        """A corpus that the old rule passes measures nothing. One that it always fails has no controls."""
        joined = Counter(join_transcript(case["expectedRawSegments"]) == case["expectedDisplay"]
                         for case in self.cases if case["isDeterministic"] and len(case["segments"]) > 1)
        self.assertGreaterEqual(joined[False], 60)
        self.assertGreaterEqual(joined[True], 30)

    def test_no_path_address_or_secret(self):
        for name, pattern in {
            "address": r"\w+://|www\.|\blocalhost\b|\b\d{1,3}(?:\.\d{1,3}){3}\b",
            "mail": r"[\w.+-]+@[\w-]+",
            "path": r"(?i)(?:^|[\s\"'(=])(?:~|\.{1,2})?/[a-z_.][\w.-]*|\b[a-z]:\\{1,2}\w|\\\\{2}\w",
            "secret": r"(?i)\b(?:password|passwd|secret|token|api[_-]?key|bearer)\b|\b[0-9a-f]{32,}\b",
            "note": r"(?i)\b(?:todo|fixme|confidential|internal|private)\b",
        }.items():
            self.assertIsNone(re.search(pattern, self.source), name)


if __name__ == "__main__":
    unittest.main()
