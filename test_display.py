"""The display layer: the rules, the offsets and the session. No audio, no model.

The checks that random input goes through are functions, and ControlTests feeds them broken displays: a check that
accepts everything would prove nothing.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import replace
import random
import subprocess
import sys
import time
import unittest

import local_voice_runtime
from local_voice_runtime import display as module
from local_voice_runtime.contracts import Commit, End, Partial, Problem, WireEncoder, join_transcript
from local_voice_runtime.display import (
    MAX_TAIL_SEGMENTS, DisplayRange, DisplaySegment, DisplayTimeRange, SettledDisplay, TranscriptDisplay,
    TranscriptDisplaySession, format_transcript_display, join_punctuation, map_display_to_raw, map_raw_to_display, to_code_point_offset,
    to_utf16_offset,
)

SEED = 20261225
LOCALES = ("preserve", "zh", "en")
FULL_WIDTH = {chr(point) for first, last in ((0xFF10, 0xFF19), (0xFF21, 0xFF3A), (0xFF41, 0xFF5A))
              for point in range(first, last + 1)}
# Pieces that meet in ways that matter: numbers, marks, codes, counters, wide forms, emoji, white space, nothing.
PIECES = (
    "", "0", "3", "14", "05", "007", "234", "2026", "12", "31", ".", ",", ":", "-", "/", "%", ".14", ":05", "-007", "3.", "12:",
    "1,", "10 -", " 3", "3 ", "A", "RX", "B-", "x", "v", "V", " v", "v2", "kHz", "Step", "ok", "第", "页", "件", "年", "月", "日", "点",
    "时", "一共", "温度", "左右", "。", "，", "！", "（", "）", "(", ")", "?", "１２", "３", "．", "：", "－", "％", "Ａ", "🚀", "𠀀", "\u200d", "👩",
    "\ufe0f", "\u0301", " ", "3.14", "10-3", "03-04", "5 v", "3。14", "，2", "a.b", "２，３", "1.5 3", ".14 next", "well-known",
)
# Written form of the borders, their evidence, then the display in preserve, zh and en, and the ambiguity.
GOLDEN = (
    ("3|.|14", "continuous", "3.14", "3.14", "3.14", None, ()),
    ("3|.14", "continuous", "3.14", "3.14", "3.14", None, ()),
    ("3.|14", "continuous", "3. 14", "3. 14", "3. 14", "decimal-vs-sentence-period", ("3. 14", "3.14")),
    ("0|.|005", "continuous", "0.005", "0.005", "0.005", None, ()),
    ("1|,|234|.|50", "continuous", "1,234.50", "1,234.50", "1,234.50", None, ()),
    ("1|,|234", "continuous", "1,234", "1,234", "1,234", None, ()),
    ("3|,|14", "continuous", "3 , 14", "3 , 14", "3 , 14", "numeric-adjacency", ("3 , 14", "3,14")),
    ("1,|23", "continuous", "1, 23", "1, 23", "1, 23", None, ()),
    ("2|.|50|%", "continuous", "2.50%", "2.50%", "2.50%", None, ()),
    ("A|-|007", "continuous", "A-007", "A-007", "A-007", None, ()),
    ("RX|-|0042", "continuous", "RX-0042", "RX-0042", "RX-0042", None, ()),
    ("B|-|102", "continuous", "B - 102", "B - 102", "B - 102", "id-vs-subtraction", ("B - 102", "B-102")),
    ("x|-|1", "continuous", "x - 1", "x - 1", "x - 1", "id-vs-subtraction", ("x - 1", "x-1")),
    ("03|-|04", "continuous", "03-04", "03-04", "03-04", "leading-zero-id-or-date", ("03-04", "03/04")),
    ("03-04", "continuous", "03-04", "03-04", "03-04", "leading-zero-id-or-date", ("03-04", "03/04")),
    ("001|-|002", "continuous", "001-002", "001-002", "001-002", None, ()),
    ("10|-|3", "continuous", "10 - 3", "10 - 3", "10 - 3", "id-vs-subtraction", ("10 - 3", "10-3")),
    ("10-3", "continuous", "10-3", "10-3", "10-3", "id-vs-subtraction", ("10-3", "10 - 3")),
    ("-|42.75", "continuous", "- 42.75", "- 42.75", "- 42.75", "id-vs-subtraction", ("- 42.75", "-42.75")),
    ("-42.75", "continuous", "-42.75", "-42.75", "-42.75", None, ()),
    ("12|:|05", "continuous", "12:05", "12:05", "12:05", None, ()),
    ("12:|05", "continuous", "12: 05", "12: 05", "12: 05", "numeric-adjacency", ("12: 05", "12:05")),
    ("08|:|30|:|15", "continuous", "08:30:15", "08:30:15", "08:30:15", None, ()),
    ("2026|-|12|-|25", "continuous", "2026-12-25", "2026-12-25", "2026-12-25", None, ()),
    ("2026|/|12|/|25", "continuous", "2026/12/25", "2026/12/25", "2026/12/25", None, ()),
    ("2026|年|12|月|25|日", "continuous", "2026年12月25日", "2026年12月25日", "2026年12月25日", None, ()),
    ("12|34", "continuous", "12 34", "12 34", "12 34", "numeric-adjacency", ("12 34", "1234")),
    ("3|.|1|4", "continuous", "3 . 1 4", "3 . 1 4", "3 . 1 4", "numeric-adjacency", ("3 . 1 4", "3.14")),
    ("１２|３４", "continuous", "１２ ３４", "１２ ３４", "１２ ３４", "numeric-adjacency", ("１２ ３４", "１２３４")),
    ("3|。|14", "continuous", "3 。 14", "3。14", "3。14", "decimal-vs-sentence-period", ("3 。 14", "3。14", "3.14")),
    ("第3。14条", "continuous", "第3。14条", "第3。14条", "第3。14条", "decimal-vs-sentence-period", ("3。14", "3.14")),
    ("第|1|2|章", "continuous", "第 1 2 章", "第 1 2 章", "第 1 2 章", "numeric-adjacency", ("1 2", "12")),
    ("第|12|页", "continuous", "第12页", "第12页", "第12页", None, ()),
    ("一共|12|件", "continuous", "一共12件", "一共12件", "一共12件", None, ()),
    ("温度|25|左右", "continuous", "温度 25 左右", "温度25左右", "温度 25 左右", None, ()),
    ("16|kHz", "continuous", "16 kHz", "16 kHz", "16 kHz", None, ()),
    ("20|°C", "continuous", "20 °C", "20 °C", "20 °C", None, ()),
    ("v|2", "continuous", "v2", "v2", "v2", None, ()),
    ("5|v|2", "continuous", "5 v 2", "5 v 2", "5 v 2", None, ()),
    ("v|2|.|1", "continuous", "v2.1", "v2.1", "v2.1", None, ()),
    ("３|．|１４", "continuous", "３．１４", "３．１４", "３．１４", None, ()),
    ("3|．|14", "continuous", "3．14", "3．14", "3．14", None, ()),
    ("１２|：|０５", "continuous", "１２：０５", "１２：０５", "１２：０５", None, ()),
    ("Ａ|－|００７", "continuous", "Ａ－００７", "Ａ－００７", "Ａ－００７", None, ()),
    ("２|．|５０|％", "continuous", "２．５０％", "２．５０％", "２．５０％", None, ()),
    ("１|，|２３４|．|５０", "continuous", "１，２３４．５０", "１，２３４．５０", "１，２３４．５０", None, ()),
    ("１，２", "continuous", "１，２", "１，２", "１，２", "fullwidth-numeric-punctuation", ("１，２", "１,２")),
    ("3|，|14", "continuous", "3 ， 14", "3 ， 14", "3 ， 14", "fullwidth-numeric-punctuation", ("3 ， 14", "3，14", "3,14")),
    ("Step|3|.|Next", "continuous", "Step 3 . Next", "Step 3. Next", "Step 3. Next", None, ()),
    ("今天|，|继续", "continuous", "今天，继续", "今天，继续", "今天，继续", None, ()),
    ("今天|，|Hello|,|world", "continuous", "今天， Hello , world", "今天，Hello, world", "今天，Hello, world", None, ()),
    ("costs|.5", "continuous", "costs .5", "costs .5", "costs .5", None, ()),
    ("版本|3|.|14|🚀", "continuous", "版本 3.14 🚀", "版本3.14 🚀", "版本 3.14 🚀", None, ()),
    ("运行|Node|24|测试", "continuous", "运行 Node 24 测试", "运行 Node 24 测试", "运行 Node 24 测试", None, ()),
    ("well|-|known", "continuous", "well - known", "well - known", "well - known", None, ()),
    ("3|.|14", "unknown", "3 . 14", "3 . 14", "3 . 14", "missing-continuity", ("3 . 14", "3.14")),
    ("3|.|14", "boundary", "3 . 14", "3 . 14", "3 . 14", "time-gap-boundary", ("3 . 14", "3.14")),
    ("12|:05", "unknown", "12 :05", "12 :05", "12 :05", "missing-continuity", ("12 :05", "12:05")),
    ("12|:05", "boundary", "12 :05", "12 :05", "12 :05", "time-gap-boundary", ("12 :05", "12:05")),
    ("3.|14", "unknown", "3. 14", "3. 14", "3. 14", "decimal-vs-sentence-period", ("3. 14", "3.14")),
    ("3.|14", "boundary", "3. 14", "3. 14", "3. 14", "decimal-vs-sentence-period", ("3. 14", "3.14")),
    ("12|34", "unknown", "12 34", "12 34", "12 34", "numeric-adjacency", ("12 34", "1234")),
    ("12|34", "boundary", "12 34", "12 34", "12 34", "numeric-adjacency", ("12 34", "1234")),
    ("１２|３４", "unknown", "１２ ３４", "１２ ３４", "１２ ３４", "numeric-adjacency", ("１２ ３４", "１２３４")),
    ("１２|３４", "boundary", "１２ ３４", "１２ ３４", "１２ ３４", "numeric-adjacency", ("１２ ３４", "１２３４")),
    ("３|．|１４", "unknown", "３ ． １４", "３ ． １４", "３ ． １４", "missing-continuity", ("３ ． １４", "３．１４")),
    ("３|．|１４", "boundary", "３ ． １４", "３ ． １４", "３ ． １４", "time-gap-boundary", ("３ ． １４", "３．１４")),
    ("03|-|04", "unknown", "03 - 04", "03 - 04", "03 - 04", "missing-continuity", ("03 - 04", "03-04", "03/04")),
    ("03|-|04", "boundary", "03 - 04", "03 - 04", "03 - 04", "time-gap-boundary", ("03 - 04", "03-04", "03/04")),
    ("第|12|页", "unknown", "第 12 页", "第 12 页", "第 12 页", None, ()),
    ("第|12|页", "boundary", "第 12 页", "第 12 页", "第 12 页", None, ()),
    ("今天|，|继续", "unknown", "今天，继续", "今天，继续", "今天，继续", None, ()),
    ("今天|，|继续", "boundary", "今天，继续", "今天，继续", "今天，继续", None, ()),
)


def make(marked: str, evidence="continuous") -> list[dict]:
    return [{"text": text, "continuity": evidence} for text in marked.split("|")]


def random_segments(rng: random.Random, most: int = 9) -> list[dict]:
    """Segments with every kind of evidence, also missing, contradicting and malformed evidence."""
    out, at, index = [], rng.randrange(3) * 1600, rng.randrange(3)
    style = rng.choice(("strings", "samples", "ms", "marks", "mixed", "mixed"))
    for _ in range(rng.randint(1, most)):
        item: dict = {"text": "".join(rng.choices(PIECES, k=rng.choice((1, 1, 1, 2, 3))))}
        if style in ("samples", "mixed"):
            at += rng.choice((0, 0, 0, 0, 2560, 2561, 32_000, -100))
            at = max(at, 0)
            item["startSample"], item["endSample"] = at, at + 1600
            at += 1600
            index += rng.choice((1, 1, 1, 1, 1, 0, 2))
            item["segmentIndex"] = index
            if rng.random() < 0.4:
                item["forced"] = rng.random() < 0.7
        if style == "ms":
            item["timestamps"] = {"startMs": at, "endMs": at + 100.5}
            at += rng.choice((100.5, 100.5, 260.5, 261))
            item["segmentId"] = f"s{rng.randrange(20)}"
        if style in ("marks", "mixed") and rng.random() < 0.6:
            item["continuity"] = rng.choice(("continuous", "continuous", "continuous", "boundary", "unknown"))
        if style == "mixed":
            if rng.random() < 0.1:
                item.update(rng.choice((
                    {"startSample": "0"}, {"endSample": None}, {"segmentIndex": -1}, {"continuity": "maybe"}, {"forced": 1},
                    {"kind": "noise"}, {"startSample": -5}, {"startMs": 1, "endMs": 5, "startSample": 9, "endSample": 1},
                )))
            if rng.random() < 0.08:
                item.update(text="", kind=rng.choice(("silence", "gap")))
            if rng.random() < 0.05:
                item["recordingId"] = "other"
        out.append(item)
    return out


def solid(text: str) -> str:
    return "".join(char for char in text if char not in module._SPACE)


def problems(shown: TranscriptDisplay, texts: list[str]) -> list[str]:
    """Every promise about one display that needs no second implementation."""
    out = []
    raw, text = shown.raw_text, shown.display_text
    if raw != "".join(texts) or [raw[s.raw.start:s.raw.end] for s in shown.spans] != texts:
        out.append("raw text")
    if solid(text) != solid(raw):
        out.append("characters")
    if [text[s.display.start:s.display.end] for s in shown.spans] != texts:
        out.append("span text")
    end = last = 0
    for span in shown.spans:
        if text[end:span.display.start] not in ("", " ") or (span.locatable is not (span.time_range is not None)):
            out.append("span")
        if last and span.raw.end > span.raw.start:
            fold = raw[span.raw.start - 1:span.raw.start + 1].translate(module._FOLD)
            if all(char in "0123456789" for char in fold) and span.display.start == end:
                out.append("digits touch")
        end, last = span.display.end, span.raw.end
    if end != len(text):
        out.append("end")
    ranges = [(a.raw_range.start, a.raw_range.end) for a in shown.ambiguities]
    if ranges != sorted(ranges):
        out.append("order")
    for item in shown.ambiguities:
        r, d = item.raw_range, item.display_range
        if (raw[r.start:r.end], text[d.start:d.end]) != (item.raw_text, item.display_text) or not item.raw_text:
            out.append("ambiguity text")
        if len(set(item.candidates)) != len(item.candidates) or len(item.candidates) < 2 or item.candidates[0] != item.display_text:
            out.append("candidates")
        where = map_raw_to_display(shown, r.start, r.end)
        if (where.display, where.source_indexes, where.source_segment_ids) != (d, item.source_indexes, item.source_segment_ids):
            out.append("ambiguity sources")
    return out


def lost(shown: TranscriptDisplay, start: int, end: int, to_display=map_raw_to_display, to_raw=map_display_to_raw) -> list[str]:
    """Broken round trips of raw[start:end], and of display[start:end] where that exists."""
    out = []
    if start < end:
        there = to_display(shown, start, end)
        back = to_raw(shown, there.display.start, there.display.end)
        if (back.raw, back.display, back.source_indexes) != (there.raw, there.display, there.source_indexes):
            out.append("raw")
        if solid(shown.display_text[there.display.start:there.display.end]) != solid(shown.raw_text[start:end]):
            out.append("raw text")
        holds = tuple(s.index for s in shown.spans if max(s.raw.start, start) < min(s.raw.end, end))
        if there.source_indexes != holds:
            out.append("sources")
        if end <= len(shown.display_text):
            back = to_raw(shown, start, end)
            if back.raw.start < back.raw.end:
                again = to_display(shown, back.raw.start, back.raw.end)
                left, right = shown.display_text[start:back.display.start], shown.display_text[back.display.end:end]
                if again.display != back.display or left not in ("", " ") or right not in ("", " "):
                    out.append("display")
            elif shown.display_text[start:end] != " " or back.source_indexes:
                out.append("separator")
    return out


def joined(chunks: list[SettledDisplay]) -> TranscriptDisplay:
    """Chunks as one display, by the offsets that they carry. Independent of what the session does for state()."""
    spans, open_, raw, text = [], [], "", ""
    for chunk in chunks:
        assert (chunk.raw_offset, chunk.display_offset, chunk.first_index) == (len(raw), len(text), len(spans))

        def move(where, by):
            return DisplayRange(where.start + by, where.end + by)

        open_ += [replace(a, raw_range=move(a.raw_range, len(raw)), display_range=move(a.display_range, len(text)),
                          source_indexes=tuple(i + len(spans) for i in a.source_indexes)) for a in chunk.ambiguities]
        spans += [replace(s, index=s.index + chunk.first_index, raw=move(s.raw, len(raw)), display=move(s.display, len(text)))
                  for s in chunk.spans]
        raw, text = raw + chunk.raw_text, text + chunk.display_text
    located = {s.locatable for s in spans if s.raw.start < s.raw.end}
    status = "missing" if True not in located else "partial" if False in located else "complete"
    return TranscriptDisplay(raw, text, tuple(spans), tuple(open_), status)


def plain(chunk: TranscriptDisplay) -> TranscriptDisplay:
    return TranscriptDisplay(chunk.raw_text, chunk.display_text, chunk.spans, chunk.ambiguities, chunk.timestamp_status)


def final(index: int, text: str, revision: int = 0, **more) -> dict:
    return {"type": "transcript", "segmentIndex": index, "revision": revision, "text": text, "isFinal": True, **more}


def partial(index: int, text: str, revision: int = 0, **more) -> dict:
    return {**final(index, text, revision), "isFinal": False, **more}


class FormatTests(unittest.TestCase):
    def test_golden_table(self):
        for marked, evidence, preserve, zh, en, kind, candidates in GOLDEN:
            for locale, text in zip(LOCALES, (preserve, zh, en)):
                with self.subTest(marked, evidence=evidence, locale=locale):
                    shown = format_transcript_display(make(marked, evidence), locale=locale)
                    self.assertEqual(shown.display_text, text)
                    self.assertEqual([a.kind for a in shown.ambiguities], [kind] if kind else [])
                    if locale == "preserve" and kind:
                        self.assertEqual(shown.ambiguities[0].candidates, candidates)

    def test_seeded_input_keeps_every_promise(self):
        rng, flagged = random.Random(SEED), Counter()
        for _ in range(4000):
            segments, locale = random_segments(rng), rng.choice(LOCALES)
            texts = [segment["text"] for segment in segments]
            shown = format_transcript_display(segments, locale=locale)
            self.assertEqual(problems(shown, texts), [], (segments, locale))
            flagged.update(a.kind for a in shown.ambiguities)
            size = len(shown.raw_text)
            for _ in range(4):
                start, end = sorted((rng.randint(0, size), rng.randint(0, size)))
                self.assertEqual(lost(shown, start, end), [], (segments, locale, start, end))
        self.assertEqual(len(flagged), 7)
        self.assertGreater(min(flagged.values()), 20)

    def test_strings_alone_look_as_they_do_today(self):
        rng = random.Random(SEED)
        for _ in range(4000):
            parts = rng.choices([piece for piece in PIECES if not FULL_WIDTH & set(piece)], k=rng.randint(0, 9))
            self.assertEqual(format_transcript_display(parts).display_text, join_transcript(parts), parts)
        self.assertEqual(join_transcript(["１２", "３４"]), "１２３４")
        self.assertEqual(format_transcript_display(["１２", "３４"]).display_text, "１２ ３４")

    def test_evidence_rows_and_their_order(self):
        def found(*segments, **options):
            return format_transcript_display(segments, **options).spans[-1].continuity

        def at(start, end, **more):
            return {"text": "a", "startSample": start, "endSample": end, **more}

        gap, silence = {"text": "", "kind": "gap"}, {"text": "", "kind": "silence"}
        mark = {"text": "a", "continuity": "continuous"}
        rows = (
            ("boundary", at(0, 9), gap, mark), ("boundary", at(0, 9), silence, at(9, 18)),
            ("boundary", at(0, 9), {"text": "", "continuity": "boundary"}, {"text": "", "continuity": "unknown"}, mark),
            ("boundary", at(0, 9, recordingId="r"), mark), ("boundary", at(0, 9, recordingId="r"), {**mark, "recordingId": "s"}),
            ("unknown", at(0, 9), {"text": "", "continuity": "unknown"}, mark),
            ("continuous", at(0, 9, forced=False), {"text": ""}, mark), ("unknown", at(0, 9), at(9, 18, continuity="unknown")),
            ("boundary", at(0, 9, forced=False), at(9, 18)), ("boundary", at(0, 9, forced=False), "a"),
            ("continuous", at(0, 9), at(2569, 2570)), ("boundary", at(0, 9), at(2570, 2571)),
            ("boundary", at(0, 9, forced=True), at(2570, 2571)),
            ("unknown", at(0, 9, segmentIndex=1), at(9, 18, segmentIndex=3)),
            ("unknown", at(0, 9, segmentIndex=1, forced=True), at(9, 18, segmentIndex=1)),
            ("continuous", at(0, 9, segmentIndex=1), {"text": "", "segmentIndex": 2}, at(9, 18, segmentIndex=3)),
            ("unknown", at(0, 9, segmentIndex=1), {"text": "", "segmentIndex": 3}, at(9, 18, segmentIndex=4)),
            ("continuous", at(0, 9, segmentIndex=1), {"text": ""}, at(9, 18, segmentIndex=7)),
            ("continuous", {"text": "a", "forced": True}, "a"), ("unknown", "a", "a"), ("unknown", at(0, 9), "a"),
            ("unknown", at(0, 9), at(8, 18)), ("unknown", at(0, 9, forced=True), at(8, 18)), ("continuous", at(0, 9), at(9, 18)),
        )
        for wanted, *segments in rows:
            with self.subTest(segments):
                self.assertEqual(found(*segments), wanted)
        self.assertEqual(found(at(0, 16), at(32, 48), max_continuous_gap_ms=0), "boundary")
        self.assertEqual(found(at(0, 16), at(3216, 3232), max_continuous_gap_ms=200), "continuous")

    def test_commits_of_a_session(self):
        cut = [Commit(0, 16_000, 0, "speech", 2, "一共 3", forced=True), Commit(16_000, 32_000, 1, "speech", 1, ".14")]
        shown = format_transcript_display(cut)
        self.assertEqual((shown.display_text, shown.ambiguities, shown.timestamp_status), ("一共 3.14", (), "complete"))
        self.assertEqual(shown.spans[1].time_range, DisplayTimeRange(1000, 2000))
        self.assertEqual([span.source_segment_id for span in shown.spans], ["0", "1"])
        # The samples touch, but the runtime itself says that the speaker had paused.
        paused = format_transcript_display([replace(cut[0], forced=False), cut[1]])
        self.assertEqual((paused.display_text, paused.ambiguities[0].kind), ("一共 3 .14", "time-gap-boundary"))
        encoder = WireEncoder("r")
        wire = [line for commit in cut for line in encoder.encode(commit) if line["type"] == "transcript"]
        self.assertEqual(format_transcript_display(wire).display_text, "一共 3.14")
        segments = [DisplaySegment("3", segment_id="a", start_ms=0, end_ms=5),
                    DisplaySegment(".14", timestamps=DisplayTimeRange(5, 9))]
        self.assertEqual(format_transcript_display(segments).display_text, "3.14")

    def test_a_missing_time_is_never_invented(self):
        shown = format_transcript_display(["3", {"text": ".14", "startSample": 5}, {"text": "ok", "startMs": 1, "endMs": 2}])
        self.assertEqual([span.locatable for span in shown.spans], [False, False, True])
        self.assertEqual([span.time_range for span in shown.spans], [None, None, DisplayTimeRange(1, 2)])
        self.assertEqual(shown.timestamp_status, "partial")
        self.assertEqual(format_transcript_display(["a", "b"]).timestamp_status, "missing")
        self.assertEqual(format_transcript_display([]), TranscriptDisplay("", "", (), (), "missing"))
        for bad in ((float("nan"), 1), (0, float("inf")), (5, 4), (-1, 4), (True, 4), (0, 10**400)):
            self.assertFalse(format_transcript_display([{"text": "a", "startMs": bad[0], "endMs": bad[1]}]).spans[0].locatable)

    def test_zh_keeps_a_space_after_a_number_with_a_space_inside(self):
        self.assertEqual(format_transcript_display(make("共12|/|03-04|－"), locale="zh").display_text, "共12 / 03-04 －")

    def test_input_errors(self):
        for bad in ([None], [3], [{"text": None}], [{}], [DisplaySegment(3)], "3.14", {"text": "a"}):
            with self.assertRaises(TypeError):
                format_transcript_display(bad)
        for options in ({"locale": "fr"}, {"max_continuous_gap_ms": -1}, {"max_continuous_gap_ms": float("nan")},
                        {"max_continuous_gap_ms": True}):
            with self.assertRaises(ValueError):
                format_transcript_display([], **options)
        self.assertEqual(format_transcript_display(["a\ud800", "\ud83d\ude80"]).raw_text, "a\ufffd🚀")

    def test_long_input_takes_linear_time(self):
        begin = time.monotonic()
        for text in ("1", "1.", "，", "-", " ", "a-", "3。"):
            segments = [{"text": text, "continuity": "continuous"}] * 5_000
            self.assertEqual(len(format_transcript_display(segments).spans), 5_000)
            format_transcript_display([text * 50_000])
        self.assertLess(time.monotonic() - begin, 20)  # Quadratic time would need minutes.

    def test_the_package_loads_it_on_first_use(self):
        self.assertLessEqual(set(module.__all__), set(local_voice_runtime.__all__))
        self.assertIs(local_voice_runtime.format_transcript_display, format_transcript_display)
        code = "import sys, local_voice_runtime as r; a = 'local_voice_runtime.display' in sys.modules; r.DisplaySpan; print(a)"
        self.assertEqual(subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout, "False\n")


class OffsetTests(unittest.TestCase):
    def test_the_example_of_the_contract(self):
        shown = format_transcript_display(make("版本|3|.|14|🚀"))
        self.assertEqual((shown.raw_text, shown.display_text), ("版本3.14🚀", "版本 3.14 🚀"))
        self.assertEqual([(s.raw.start, s.raw.end, s.display.start, s.display.end) for s in shown.spans],
                         [(0, 2, 0, 2), (2, 3, 3, 4), (3, 4, 4, 5), (4, 6, 5, 7), (6, 7, 8, 9)])
        where = map_raw_to_display(shown, 1, 3)
        self.assertEqual((where.display, where.source_indexes), (DisplayRange(1, 4), (0, 1)))
        only = map_display_to_raw(shown, 2, 3)  # The separator.
        self.assertEqual((only.raw, only.display, only.source_indexes), (DisplayRange(2, 2), DisplayRange(2, 3), ()))
        self.assertEqual(map_display_to_raw(shown, 2, 4).raw, DisplayRange(2, 3))
        self.assertEqual(map_raw_to_display(shown, 2, 2).display, DisplayRange(3, 3))
        self.assertEqual(map_raw_to_display(shown, 7, 7).display, DisplayRange(9, 9))
        self.assertEqual(map_display_to_raw(shown, 2, 2).raw, DisplayRange(2, 2))
        self.assertEqual(map_display_to_raw(shown, 9, 9).raw, DisplayRange(7, 7))
        for convert in (map_raw_to_display, map_display_to_raw):
            for bad in ((-1, 2), (2, 1), (0, 99), (0.0, 1), (True, 1), (None, 1)):
                with self.assertRaises(ValueError):
                    convert(shown, *bad)

    def test_utf16_offsets(self):
        text = "a🚀𠀀b"
        self.assertEqual([to_code_point_offset(text, i) for i in range(7)], [0, 1, 1, 2, 2, 3, 4])
        self.assertEqual([to_utf16_offset(text, i) for i in range(5)], [0, 1, 3, 5, 6])
        self.assertEqual(to_code_point_offset("", 0), 0)
        for convert, bad in ((to_code_point_offset, 7), (to_utf16_offset, 5)):
            for value in (bad, -1, 1.0, None):
                with self.assertRaises(ValueError):
                    convert(text, value)


class SessionTests(unittest.TestCase):
    def feed(self, session, events):
        """Pushes and returns the settled chunks."""
        chunks = []
        for event in events:
            result = session.push(event)
            self.assertEqual(result.status, "accepted", event)
            if result.settled:
                chunks.append(result.settled)
        return chunks

    def test_every_prefix_equals_the_batch_result(self):
        rng = random.Random(SEED)
        for round_ in range(1200):
            segments, locale = random_segments(rng, 14), rng.choice(LOCALES)
            collect = round_ % 2 == 0
            session = TranscriptDisplaySession(locale=locale, collect_text=collect, start_index=5)
            chunks = []
            for i, segment in enumerate(segments):
                segment.update(segmentIndex=5 + i, type="transcript", revision=0, isFinal=True)
                segment.pop("recordingId", None)
                chunks += self.feed(session, [segment])
                batch = format_transcript_display(segments[: i + 1], locale=locale)
                state = session.state()
                self.assertEqual(problems(state.committed, [s["text"] for s in segments[i + 1 - len(state.committed.spans): i + 1]]), [])
                if collect:
                    self.assertEqual(plain(state.committed), batch, segments[: i + 1])
                else:
                    self.assertEqual(joined([*chunks, state.committed]), batch, segments[: i + 1])
            rest = session.push({"type": "end", "segments": 5 + len(segments)}).settled
            self.assertEqual(joined(chunks + ([rest] if rest else [])), batch)
            self.assertEqual(session.state().status, "completed")

    def test_the_hold_moves_left_until_no_number_is_cut(self):
        session = TranscriptDisplaySession()
        segments = make("ok|1|.5 3|.14 next")
        chunks = self.feed(session, [final(i, **s) for i, s in enumerate(segments)])
        self.assertEqual("".join(chunk.display_text for chunk in chunks), "ok")
        self.assertEqual(session.state().committed.display_text, "ok 1.5 3.14 next")

    def test_at_the_limit_a_number_is_split_and_never_merged(self):
        for text, after, separator in (("３", "．１４", " "), ("3", "4", " "), ("3", "页", " "), ("３", "页", "")):
            session = TranscriptDisplaySession(collect_text=False)
            settled = self.feed(session, [final(i, text, continuity="continuous") for i in range(MAX_TAIL_SEGMENTS)])
            self.assertEqual([len(chunk.spans) for chunk in settled], [MAX_TAIL_SEGMENTS])
            self.assertEqual(session.state().committed.spans, ())
            rest = session.push(final(MAX_TAIL_SEGMENTS, after, continuity="continuous")).settled or session.cancel()
            self.assertEqual((rest.display_text, rest.spans[0].continuity), (separator + after, "unknown"))

    def test_partials_change_only_themselves(self):
        session = TranscriptDisplaySession("r")
        tag = {"recordingId": "r", "continuity": "continuous"}
        session.push(final(0, "圆周率", **tag))
        session.push(final(1, "3", **tag))
        for revision, (text, shown) in enumerate(((".1", ".1"), (".14", ".14"), ("好", " 好"), (".14 约", ".14 约"))):
            self.assertEqual(session.push(partial(2, text, revision, **tag)).status, "accepted")
            state = session.state()
            self.assertEqual((state.committed.display_text, state.partial.display_text), ("圆周率 3", shown))
        self.assertEqual(session.push(partial(2, "old", 3, **tag)).reason, "stale-or-duplicate")
        self.assertEqual(session.push(partial(2, "old", 1, **tag)).reason, "stale-or-duplicate")
        session.push(final(2, ".14", 9, **tag))
        state = session.state()
        self.assertEqual((state.committed.display_text, state.partial, state.dropped_partials), ("圆周率 3.14", None, 0))

    def test_a_partial_never_moves_a_committed_space(self):
        rng = random.Random(SEED)
        for _ in range(1500):
            segments = random_segments(rng, 8)
            session, cut = TranscriptDisplaySession(locale=rng.choice(LOCALES)), rng.randint(0, len(segments) - 1)
            for i, segment in enumerate(segments[:cut]):
                segment.pop("recordingId", None)
                self.assertEqual(session.push({**segment, **final(i, segment["text"])}).status, "accepted")
            before = session.state()
            for i, segment in enumerate(segments[cut:], cut):
                segment.pop("recordingId", None)
                session.push({**segment, **partial(i, segment["text"])})
            after = session.state()
            self.assertEqual(after.committed, before.committed)
            self.assertEqual(problems(after.partial, [s["text"] for s in segments[cut:]]), [])
            a, b = before.committed.raw_text[-1:], after.partial.raw_text[:1]
            if all(char and char.translate(module._FOLD) in "0123456789" for char in (a, b)):
                self.assertEqual(after.partial.display_text[0], " ")

    def test_finals_commit_once_in_any_order(self):
        texts = ["一共", "3", ".14", "件", "，", "好", "对", "对", "12", "34"]
        batch = format_transcript_display([{"text": t, "segmentIndex": i, "continuity": "continuous"} for i, t in enumerate(texts)])
        fixed = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [9, 8, 7, 6, 5, 4, 3, 2, 1, 0], [1, 0, 3, 2, 5, 4, 7, 6, 9, 8]]
        rng = random.Random(SEED)
        for order in fixed + [rng.sample(range(10), 10) for _ in range(200)]:
            session, chunks, seen = TranscriptDisplaySession("r"), [], set()
            for i in order:
                for revision, text in ((2, texts[i]), (2, texts[i]), (3, "changed")):  # The original, then two repeats.
                    result = session.push(final(i, text, revision, recordingId="r", continuity="continuous"))
                    self.assertEqual(result.status, "ignored" if i in seen else "accepted")
                    seen.add(i)
                    if result.settled:
                        chunks.append(result.settled)
            state = session.state()
            self.assertEqual((state.commits, plain(state.committed)), (10, batch))
            rest = session.push({"type": "end", "recordingId": "r", "segments": 10}).settled
            self.assertEqual(joined(chunks + ([rest] if rest else [])), batch)

    def test_an_old_recording_changes_nothing(self):
        for named in (True, False):  # Without a name, the first accepted transcript or gap binds the session.
            session = TranscriptDisplaySession("new" if named else None)
            session.push(final(0, "3", recordingId="new", continuity="continuous"))
            session.push(partial(1, ".1", recordingId="new", continuity="continuous"))
            before = session.state()
            self.assertEqual(before.recording_id, "new")
            for tag in ({"recordingId": "old"}, {}):
                for event in (final(1, "wrong", 9), partial(1, "wrong", 9), final(0, "wrong", 9), {"type": "resume"}, {"type": "end"},
                              {"type": "gap", "segmentIndex": 1}, {"type": "error", "recoverable": True}, {"type": "error"}):
                    self.assertEqual(session.push({**event, **tag}).reason, "recording-mismatch")
            self.assertEqual(session.state(), before)
        unnamed = TranscriptDisplaySession()
        unnamed.push(final(0, "a"))
        self.assertEqual(unnamed.push(final(1, "b", recordingId="r")).reason, "recording-mismatch")

    def test_disconnect_gap_and_resume(self):
        session = TranscriptDisplaySession("r")
        encoder = WireEncoder("r")
        lines = [
            *encoder.encode(Commit(0, 16_000, 0, "speech", 1, "会议 12", forced=True)),
            *encoder.encode(Partial(16_000, 20_000, 1, 7, "", ":0")),
            *encoder.encode(Problem("engine-failed", "ValueError", True, 16_000, "wait")),
        ]
        self.feed(session, lines)
        state = session.state()
        self.assertEqual((state.status, state.partial, state.dropped_partials), ("paused", None, 1))
        for event in (final(1, ":05", recordingId="r"), {"type": "gap", "segmentIndex": 1, "recordingId": "r"},
                      {"type": "end", "recordingId": "r"}):
            self.assertEqual(session.push(event).reason, "paused")
        self.feed(session, encoder.encode(Commit(16_000, 48_000, 1, "gap", reason="disconnect")))
        self.assertEqual(session.push(partial(2, ":", 0, recordingId="r")).status, "accepted")  # Revisions start again.
        self.feed(session, encoder.encode(Commit(48_000, 64_000, 2, "speech", 1, ":05")))
        self.feed(session, encoder.encode(End("completed", 64_000, 3, 1)))
        state = session.state()
        self.assertEqual((state.status, state.commits, state.gaps), ("completed", 3, 1))
        self.assertEqual(state.committed.display_text, "会议 12 :05")
        self.assertEqual([(a.kind, a.candidates) for a in state.committed.ambiguities],
                         [("time-gap-boundary", ("12 :05", "12:05"))])
        self.assertEqual(session.push(final(3, "late", recordingId="r")).reason, "terminal")

    def test_a_gap_replaces_the_partial_of_its_index(self):
        session = TranscriptDisplaySession()
        session.push(partial(0, "lost", 4))
        self.assertEqual(session.push({"type": "gap", "segmentIndex": 0, "reason": "overrun"}).status, "accepted")
        state = session.state()
        self.assertEqual((state.commits, state.gaps, state.partial, state.dropped_partials), (1, 1, None, 0))
        self.assertEqual(session.push(final(0, "lost", 9)).reason, "stale-or-duplicate")

    def test_an_end_waits_for_the_commits_that_it_names(self):
        session = TranscriptDisplaySession()
        session.push(final(1, "world"))
        self.assertIsNone(session.push({"type": "end", "state": "completed", "segments": 2}).settled)
        self.assertEqual(session.state().status, "recording")
        settled = session.push(final(0, "hello")).settled
        self.assertEqual((settled.display_text, session.state().status), ("hello world", "completed"))

    def test_an_end_that_waits_is_not_changed_by_another(self):
        session = TranscriptDisplaySession()
        self.feed(session, [{"type": "end", "recordingId": "a", "segments": 1}])
        self.assertEqual(session.push(final(0, "b", recordingId="b")).reason, "recording-mismatch")
        self.assertEqual(session.push({"type": "end", "recordingId": "a"}).reason, "stale-or-duplicate")
        self.assertEqual(session.push({"type": "end", "recordingId": "a", "segments": 9}).reason, "stale-or-duplicate")
        self.feed(session, [final(1, "more", recordingId="a"), final(0, "a", recordingId="a")])
        state = session.state()  # It ends at the count that it named. The final after it is lost, and counted.
        self.assertEqual((state.status, state.commits, state.dropped_partials), ("completed", 1, 1))
        counted = TranscriptDisplaySession()  # A count means indexes. With IDs the end would never come.
        self.feed(counted, [{"type": "end", "segments": 1}])
        named = {"type": "transcript", "segmentId": "a", "revision": 0, "text": "a", "isFinal": True}
        self.assertEqual(counted.push(named).reason, "invalid")
        resumed = TranscriptDisplaySession()
        self.feed(resumed, [{"type": "end", "segments": 1}, {"type": "resume"}, final(0, "a")])
        self.assertEqual(resumed.state().status, "recording")

    def test_the_last_index(self):
        session = TranscriptDisplaySession(start_index=2**53 - 1)
        self.feed(session, [final(2**53 - 1, "a"), {"type": "end"}])
        self.assertEqual(session.state().status, "completed")

    def test_only_a_valid_id_names_a_recording(self):
        for bad in ("", "\ud800", 3, None):
            unbound, bound = TranscriptDisplaySession(), TranscriptDisplaySession("r")
            self.assertEqual(unbound.push(final(0, "a", recordingId=bad)).reason, "invalid")
            self.assertEqual(bound.push(final(0, "a", recordingId=bad)).reason, "recording-mismatch")
            self.assertEqual(unbound.push({"type": "transcript", "segmentId": bad, "revision": 0, "text": "a", "isFinal": True}).reason,
                             "invalid")
            shown = format_transcript_display([{"text": "a", "segmentId": bad}])
            self.assertEqual(shown.spans[0].source_segment_id, "#0")
        with self.assertRaises(ValueError):
            TranscriptDisplaySession("\ud800")
        two = [{"text": "3", "recordingId": "\ud800"},
               {"text": ".14", "recordingId": "\ud801", "continuity": "continuous"}]
        self.assertEqual(format_transcript_display(two).spans[1].continuity, "boundary")
        free = TranscriptDisplaySession()
        self.feed(free, [{"type": "ready"}, {"type": "input", "endSample": 5}, final(0, "a", recordingId="r")])
        self.assertEqual(free.state().recording_id, "r")

    def test_a_mapping_that_calls_back_or_raises(self):
        class Hostile(dict):
            reads = 0

            def get(self, key, default=None):
                if key == self.trap:
                    self.reads += 1
                    self.act()
                return super().get(key, default)

        def refuse():
            raise RuntimeError("words that nobody may see")

        session = TranscriptDisplaySession()
        event = Hostile(final(0, "a", kind="speech"))
        event.trap, event.act = "kind", session.revoke
        self.assertEqual(session.push(event).reason, "terminal")
        self.assertEqual((session.state().commits, event.reads), (0, 1))
        event.act = refuse
        self.assertEqual(TranscriptDisplaySession().push(event).status, "accepted")
        self.assertEqual(format_transcript_display([event]).display_text, "a")
        stamps = Hostile(startMs=0, endMs=1)
        stamps.trap, stamps.act = "endMs", refuse
        self.assertFalse(format_transcript_display([{"text": "a", "timestamps": stamps}]).spans[0].locatable)
        event.trap = "text"
        with self.assertRaisesRegex(TypeError, "^Expected the text of a segment to be a string$"):
            format_transcript_display([event])
        self.assertEqual(TranscriptDisplaySession().push(event).reason, "invalid")

    def test_a_long_white_space_does_not_hide_the_digit_before_v(self):
        segments = [{"text": text, "continuity": "continuous", "segmentIndex": i}
                    for i, text in enumerate(("5" + " " * 50, "v", "2"))]
        session = TranscriptDisplaySession()
        self.feed(session, [{**final(i, ""), **s} for i, s in enumerate(segments)])
        self.assertEqual(plain(session.state().committed), format_transcript_display(segments))
        self.assertEqual(solid(session.state().committed.display_text), "5v2")
        self.assertTrue(session.state().committed.display_text.endswith("v 2"))

    def test_stop_keeps_commits_and_drops_the_rest(self):
        for name, status in (("cancel", "cancelled"), ("revoke", "revoked")):
            for discard in (False, True):
                session = TranscriptDisplaySession()
                chunks = self.feed(session, [final(0, "好"), final(1, "3"), partial(2, "maybe"), final(4, "waits")])
                rest = getattr(session, name)(discard_committed=discard)
                state = session.state()
                self.assertEqual((state.status, state.commits, state.partial, state.dropped_partials), (status, 2, None, 2))
                self.assertEqual("".join(chunk.display_text for chunk in chunks), "好")
                self.assertEqual(rest and rest.display_text, None if discard else " 3")
                self.assertEqual(state.committed.display_text, "" if discard else "好 3")
                self.assertIsNone(getattr(session, name)(discard_committed=True))
                self.assertEqual(session.state(), state)
                self.assertEqual(session.push(final(2, "late")).reason, "terminal")
        for event, status in (({"type": "error"}, "failed"), ({"type": "error", "recoverable": False}, "failed"),
                              ({"type": "end", "state": "failed"}, "failed"), ({"type": "end", "state": "cancelled"}, "cancelled")):
            session = TranscriptDisplaySession()
            self.feed(session, [final(0, "3"), partial(1, "x")])
            self.assertEqual(session.push(event).settled.display_text, "3")
            self.assertEqual((session.state().status, session.state().dropped_partials), (status, 1))

    def test_events_of_a_voice_stream(self):
        def said(name, text, revision=0, is_final=True):
            return {"type": "transcript", "segmentId": name, "revision": revision, "text": text, "isFinal": is_final}

        session = TranscriptDisplaySession(max_segments=2)
        self.feed(session, [{"type": "ready"}, said("b", "wor", 0, False), said("a", "hello"), said("b", "world", 1)])
        self.assertEqual(session.state().committed.display_text, "hello world")
        self.assertEqual([s.source_segment_id for s in session.state().committed.spans], ["a", "b"])
        for event in (said("a", "again", 5), said("a", "again", 5, False)):
            self.assertEqual(session.push(event).reason, "stale-or-duplicate")
        self.assertEqual(session.push(final(3, "other family")).reason, "invalid")
        self.assertEqual(session.push({"type": "gap", "segmentIndex": 3}).reason, "invalid")
        self.feed(session, [said("c", "x", 0, False), said("d", "y", 0, False)])
        self.assertEqual(session.push(said("e", "z", 0, False)).status, "backpressure")
        self.assertEqual(session.push(said("c", "xx", 1, False)).status, "accepted")
        self.feed(session, [{"type": "end"}])
        self.assertEqual((session.state().status, session.state().dropped_partials), ("completed", 2))

    def test_limits_and_malformed_events(self):
        session = TranscriptDisplaySession(max_segments=3)
        for bad in (None, "text", 3, [], {}, {"type": "other"}, final(-1, "a"), final(0.5, "a"), final(True, "a"), final(0, None),
                    final(0, "a", -1), final(0, "a", None), {**final(0, "a"), "isFinal": 1}, {"type": "gap"},
                    {"type": "end", "state": "done"}, {"type": "end", "segments": "2"}, {"type": "end", "segments": -1}, {**final(0, "a"), "segmentIndex": None}):
            self.assertEqual(session.push(bad).reason, "invalid", bad)
        result = session.push(final(3, "too far"))
        self.assertEqual((result.status, result.segment_index, result.max_segments), ("backpressure", 0, 3))
        self.assertEqual(session.state(), TranscriptDisplaySession(max_segments=3).state())
        kept = final(0, "3", startSample="0", endSample=-1, kind="noise", forced="yes", continuity=1)
        self.assertEqual(session.push(kept).status, "accepted")  # A bad optional field never costs the text.
        self.assertFalse(session.state().committed.spans[0].locatable)
        for options in ({"max_segments": 0}, {"start_index": -1}, {"locale": "fr"}, {"recording_id": ""}):
            with self.assertRaises(ValueError):
                TranscriptDisplaySession(**options)

    def test_state_without_text_stays_small(self):
        session = TranscriptDisplaySession(collect_text=False)
        for i in range(3000):
            session.push(partial(i, "数到 12", 0))
            session.push(final(i, "数到 12 了", 1, startSample=i * 1600, endSample=(i + 1) * 1600))
            session.push(final(i, "数到 12 了", 1))
        state = session.state()
        self.assertEqual((state.commits, len(state.committed.spans), state.partial), (3000, 0, None))
        self.assertEqual((len(session._tail), len(session._open), len(session._kept), len(session._ids)), (0, 0, 0, 0))
        self.assertLessEqual(max(len(session._context.raw), len(session._context.display)), 32)


class ControlTests(unittest.TestCase):
    """Each check above must fail when the display is wrong."""

    def setUp(self):
        self.texts = ["一共", "12", "34", "🚀", "3", "。", "14"]
        self.shown = format_transcript_display(self.texts)
        self.assertEqual(problems(self.shown, self.texts), [])

    def test_a_broken_display_is_caught(self):
        good, spans = self.shown, self.shown.spans
        item = good.ambiguities[0]
        shifted = replace(spans[2], display=DisplayRange(spans[2].display.start - 1, spans[2].display.end - 1))
        broken = {
            "a changed digit": replace(good, display_text=good.display_text.replace("34", "35")),
            "a lost character": replace(good, display_text=good.display_text.replace("🚀", "")),
            "two numbers as one": replace(good, display_text=good.display_text.replace("12 34", "1234")),
            "two numbers as one, with spans": format_like_join(self.texts),
            "a wrong offset": replace(good, spans=(*spans[:2], shifted, *spans[3:])),
            "changed raw text": replace(good, raw_text=good.raw_text.replace("3", "4")),
            "an invented time": replace(good, spans=(replace(spans[0], time_range=DisplayTimeRange(0, 1)), *spans[1:])),
            "one candidate": replace(good, ambiguities=(replace(item, candidates=item.candidates[:1]),)),
            "a wrong range": replace(good, ambiguities=(replace(item, raw_range=DisplayRange(0, 2)),)),
            "a wrong source": replace(good, ambiguities=(replace(item, source_indexes=(0,)),)),
        }
        for name, shown in broken.items():
            with self.subTest(name):
                self.assertNotEqual(problems(shown, self.texts), [])

    def test_a_broken_mapping_is_caught(self):
        def off_by_one(shown, start, end):
            where = map_raw_to_display(shown, start, end)
            return replace(where, display=DisplayRange(where.display.start, max(where.display.start, where.display.end - 1)))

        def no_separators(shown, start, end):  # As if display and raw text were the same.
            return replace(map_raw_to_display(shown, start, end), display=DisplayRange(start, end))

        for wrong in (off_by_one, no_separators):
            self.assertNotEqual(lost(self.shown, 2, 6, to_display=wrong), [])
        self.assertNotEqual(lost(self.shown, 2, 6, to_raw=lambda s, a, b: map_display_to_raw(s, a, max(a, b - 1))), [])
        self.assertEqual(lost(self.shown, 2, 6), [])

    def test_a_session_that_settles_too_early_is_caught(self):
        class Early(TranscriptDisplaySession):
            def _commit(self, entry, chunks):
                super()._commit(entry, chunks)
                if self._tail:
                    chunks.append(self._settle(self._layout(self._tail), len(self._tail)))

        for kind, same in ((TranscriptDisplaySession, True), (Early, False)):
            session, segments = kind(), make("一共|1|,|234|件")
            for i, segment in enumerate(segments):
                session.push(final(i, **segment))
            shown = session.state().committed.display_text
            self.assertEqual(shown == format_transcript_display(segments).display_text, same)


def format_like_join(texts: list[str]) -> TranscriptDisplay:
    """A consistent display that merges two numbers, as a naive formatter would."""
    good = format_transcript_display(["一共", "12", "34", "🚀", "3", "。", "14"])
    spans, at = [], 0
    for span, text in zip(good.spans, texts):
        at += 1 if span.index not in (0, 2) else 0
        spans.append(replace(span, display=DisplayRange(at, at + len(text))))
        at += len(text)
    return TranscriptDisplay(good.raw_text, "一共 1234 🚀 3 。 14", tuple(spans), (), good.timestamp_status)



class JoinPunctuationTests(unittest.TestCase):
    def test_required_and_boundary_cases(self):
        cases = (
            (["增长１０％", "-5%"], "增长１０％ -5%"),
            (["12:", "05"], "12:05"),
            (["3．", "14"], "3．14"),
            (["12", ":05"], "12:05"),
            (["12", ":", "05"], "12:05"),
            (["１２：", "０５"], "１２：０５"),
            (["3.", "14"], "3.14"),
            (["3", ".14"], "3.14"),
            (["3", "．", "14"], "3．14"),
            (["Step 3.", "14 items"], "Step 3.14 items"),
            (["10", "20"], "10 20"),
            (["１０", "２０"], "１０ ２０"),
            (["1,", "200"], "1, 200"),
            (["use", ".NET"], "use .NET"),
            (["costs", ".5"], "costs .5"),
            (["10", "%"], "10%"),
            (["１０", "％"], "１０％"),
            (["10", "‰"], "10‰"),
            (["10%", "-5%"], "10% -5%"),
            (["10%", "+5%"], "10% +5%"),
            (["10%", "5%"], "10% 5%"),
            (["增长１０％", "－５％"], "增长１０％ －５％"),
            (["增长１０％", "＋５％"], "增长１０％ ＋５％"),
            (["增长１０％", "5%"], "增长１０％ 5%"),
            (["增长１０％", "左右"], "增长１０％左右"),
            (["增长１０％", "hello"], "增长１０％ hello"),
            (["增长１０％", ")"], "增长１０％)"),
            (["增长１０％", "，"], "增长１０％，"),
            (["hello", "(", "world", ")"], "hello (world)"),
            (["hello", "（", "世界", "）"], "hello（世界）"),
            (["“", "ok", "”"], "“ok”"),
            (["‘", "a", "’"], "‘a’"),
            (["[", "1", "]"], "[1]"),
            (["你好，", "3个"], "你好，3个"),
            (["你好", "，", "世界"], "你好，世界"),
            (["你好", "世界"], "你好世界"),
            (["你好", "𠀀"], "你好𠀀"),
            (["𠀀", "好"], "𠀀好"),
            (["你好", "３个"], "你好 ３个"),
            (["hello", ",", "world"], "hello, world"),
            (["hello", "!", "next"], "hello! next"),
            (["costs", "$100", "."], "costs $100."),
            (["(", "$12.", "50", ")"], "($12.50)"),
            (["总计：", "￥100"], "总计：￥100"),
            (["temp", "-5", "C"], "temp -5 C"),
            (["10", "-5"], "10 -5"),
            (["我们在", "第3章"], "我们在第3章"),
            (["完成了", "约5分钟"], "完成了约5分钟"),
            (["他说", "在5点"], "他说在5点"),
            (["增长１０％", "约5倍"], "增长１０％约5倍"),
            (["我们在", "A5纸"], "我们在 A5纸"),
            (["你好", "-5"], "你好 -5"),
            (["hello  ", "  world"], "hello    world"),
            (["", "12:", "", "05", ""], "12:05"),
            ([], ""),
            (["a\ud800", "b"], "a\ufffd b"),
        )
        for parts, expected in cases:
            with self.subTest(parts=parts):
                self.assertEqual(join_punctuation(parts), expected)
        for bad in ("abc", [123], {"a": "b"}):
            with self.assertRaises(TypeError):
                join_punctuation(bad)  # type: ignore[arg-type]

    def test_5000_random_splits_never_mutate_characters(self):
        rng = random.Random(SEED)
        tokens = (
            "增长１０％", "-5%", "12:", "05", "3．", "14", "你好", "，", "(", ")", "（", "）",
            "“", "”", "$10", " ", "", "𠀀", "ok", ".",
        )
        for _ in range(5000):
            parts = [rng.choice(tokens) for _ in range(rng.randint(1, 6))]
            joined = join_punctuation(parts)
            self.assertEqual("".join(joined.split()), "".join("".join(parts).split()))


if __name__ == "__main__":
    unittest.main()
