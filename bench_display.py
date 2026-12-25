#!/usr/bin/env python3
"""The display layer in numbers: hand-written cases, seeded splits, and a stream of 4 simulated hours. Standard library only.

    python bench_display.py --json                       # Everything, under a minute
    python bench_display.py --only corpus,splits         # Without the stream
    python bench_display.py --parity-node dist/display.js    # The same input through TypeScript, needs Node 24

No recording is behind any number here: every text is synthetic, and the stream is not real speed. The labels and the rules
have one author, so 100% means that the code follows the contract. It does not mean that the rules suit real speech.
Prints JSON, and exits with 1 when a target is missed.
"""
from __future__ import annotations

import argparse
from array import array
from collections import Counter
import dataclasses
import gc
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import subprocess
import time
import tracemalloc

from bench_runtime import memory_mb, times
from local_voice_runtime import (
    SAMPLE_RATE, TranscriptDisplaySession, format_transcript_display, join_transcript, map_display_to_raw, map_raw_to_display,
    to_code_point_offset, to_utf16_offset,
)
from local_voice_runtime.display import _COMMA, _DIGITS, _FOLD, _RUN, _SPACE, _segment

SEED = 20261225
CORPUS = Path(__file__).with_name("fixtures") / "display-eval-corpus.json"
LOCALES = ("preserve", "zh", "en")
HOURS = 4
GROWTH_KB = 256  # Traced memory from the first hour to the last. The budget of the runtime is 5 MB in 8 hours.
MUST_BE_ZERO = (
    "falseMerge", "falseSplit", "overFlagged", "ambiguityMisrewritten", "missedAmbiguity",
    "wrongNumbers", "offsetMismatch", "duplicateCommits", "missingCommits", "changedCharacters", "streamMismatch",
)


def solid(text: str) -> str:
    return "".join(text.split())


def separators(texts: list[str], display: str) -> list[str]:
    """What stands at each border. ValueError when the display is not the texts with "" or one space between."""
    out, at = [], 0
    for text in filter(None, texts):
        if at:
            out.append("" if display.startswith(text, at) else " ")
            at += len(out[-1])
        if not display.startswith(text, at) or (out and out[-1] and display[at - 1] != " "):
            raise ValueError("The display has no alignment with its segments")
        at += len(text)
    if at != len(display):
        raise ValueError("The display has no alignment with its segments")
    return out


def numbers(text: str) -> Counter[str]:
    """The multiset of runs (contract 3.2) of a complete string, taken as one segment."""
    folded = _COMMA.sub(",", text.translate(_FOLD))
    found: Counter[str] = Counter()
    for match in _RUN.finditer(folded):
        if not any(char in _DIGITS for char in match[0]):
            continue
        start, stop = match.start(), match.end()
        if folded[start] == "-":
            i = start
            while i > 0 and folded[i - 1] in _SPACE:
                i -= 1
            if 0 < i < start and folded[i - 1] in _DIGITS:
                start += 1  # Operator minus after a digit and white space.
        found[folded[start:stop]] += 1
    return found


def inside(texts: list[str], ambiguity: dict) -> set[int]:
    """The borders inside an expected ambiguity. All of them when no candidate says where it is."""
    raw, ends, at = "".join(map(solid, texts)), [], 0
    for text in filter(None, texts):
        at += len(solid(text))
        ends.append(at)
    for candidate in map(solid, ambiguity["candidates"]):
        start = raw.find(candidate)
        if start >= 0:
            return {i for i, end in enumerate(ends[:-1]) if start < end < start + len(candidate)}
    return set(range(len(ends) - 1))


def offset_faults(shown, texts: list[str], segments: list[dict] | None = None) -> int:
    """Failed promises of the mapping, verified against enumerated segment positions and IDs."""
    expected_raw: list[tuple[int, int]] = []
    at = 0
    for text in texts:
        expected_raw.append((at, at + len(text)))
        at += len(text)
    expected_ids = (
        [_segment(segment).source(i) for i, segment in enumerate(segments)]
        if segments is not None
        else [span.source_segment_id for span in shown.spans]
    )

    def overlap(start: int, end: int) -> tuple[tuple[int, ...], tuple[str, ...]]:
        indexes = tuple(i for i, (rs, re_) in enumerate(expected_raw) if rs < re_ and max(rs, start) < min(re_, end))
        return indexes, tuple(expected_ids[i] for i in indexes)

    faults = int(len(shown.spans) != len(texts))
    prev_end = 0
    for i, (span, text, (rs, re_), sid) in enumerate(zip(shown.spans, texts, expected_raw, expected_ids)):
        faults += span.index != i
        faults += span.source_segment_id != sid
        faults += (span.raw.start, span.raw.end) != (rs, re_)
        faults += span.display.end - span.display.start != len(text)
        faults += shown.raw_text[span.raw.start:span.raw.end] != text
        faults += shown.display_text[span.display.start:span.display.end] != text
        faults += span.display.start < prev_end or shown.display_text[prev_end:span.display.start] not in ("", " ")
        prev_end = span.display.end
    if len(shown.spans) == len(texts):
        faults += prev_end != len(shown.display_text)

    checks = [
        (span.raw, span.display, (i,), (sid,))
        for i, (span, (rs, re_), sid) in enumerate(zip(shown.spans, expected_raw, expected_ids))
        if rs < re_
    ]
    for item in shown.ambiguities:
        exp_indexes, exp_ids = overlap(item.raw_range.start, item.raw_range.end)
        faults += not exp_indexes
        faults += (item.source_indexes, item.source_segment_ids) != (exp_indexes, exp_ids)
        faults += shown.raw_text[item.raw_range.start:item.raw_range.end] != item.raw_text
        faults += shown.display_text[item.display_range.start:item.display_range.end] != item.display_text
        checks.append((item.raw_range, item.display_range, exp_indexes, exp_ids))

    for raw, display, exp_indexes, exp_ids in checks:
        try:
            there = map_raw_to_display(shown, raw.start, raw.end)
            back = map_display_to_raw(shown, display.start, display.end)
        except ValueError:  # A range outside the text.
            faults += 1
            continue
        faults += (there.raw, there.display, there.source_indexes, there.source_segment_ids) != (
            raw, display, exp_indexes, exp_ids
        )
        faults += (back.raw, back.display, back.source_indexes, back.source_segment_ids) != (
            raw, display, exp_indexes, exp_ids
        )
        for text, where in ((shown.raw_text, raw), (shown.display_text, display)):
            for pos in (where.start, where.end):
                try:
                    faults += to_code_point_offset(text, to_utf16_offset(text, pos)) != pos
                except ValueError:
                    faults += 1
    return faults


def streamed(case: dict) -> tuple[str, int, int]:
    """The case as finals that each arrive twice: display, duplicate commits, and missing commits."""
    session, text, seen = TranscriptDisplaySession(locale=case["locale"], collect_text=False), "", Counter()
    expected_keys = [_segment({**segment, "segmentIndex": i}).source(i) for i, segment in enumerate(case["segments"])]
    for i, segment in enumerate(case["segments"]):
        final = {**segment, "type": "transcript", "segmentIndex": i, "revision": 1, "isFinal": True}
        for event in (final, final):
            settled = session.push(event).settled
            if settled:
                text += settled.display_text
                seen.update(span.source_segment_id for span in settled.spans)
    rest = session.cancel()
    if rest:
        text += rest.display_text
        seen.update(span.source_segment_id for span in rest.spans)
    duplicates = sum(max(0, count - 1) for count in seen.values())
    missing = sum(1 for key in expected_keys if seen[key] == 0)
    return text, duplicates, missing


def evaluate(cases: list[dict], formatter=format_transcript_display, stream=streamed) -> dict:
    """The metrics of the display contract. Which cases count as certain comes from the labels, never from the output."""
    total: Counter = Counter()
    groups: dict[str, Counter] = {}
    failed = []
    for case in cases:
        texts, gold = case["expectedRawSegments"], case["expectedDisplay"]
        wanted, certain = separators(texts, gold), case["isDeterministic"]
        shown = formatter(case["segments"], locale=case["locale"])
        faults, output = Counter(), shown.display_text
        faults["changedCharacters"] = int(shown.raw_text != "".join(texts) or solid(output) != solid(gold))
        try:
            got = separators(texts, output)
        except ValueError:  # Not only spaces differ. Every border counts as wrong.
            got = [" " if sep == "" else "" for sep in wanted]
        faults["falseMerge"] = sum(a == " " and b == "" for a, b in zip(wanted, got))
        faults["falseSplit"] = sum(a == "" and b == " " for a, b in zip(wanted, got)) if certain else 0
        faults["overFlagged"] = int(certain and bool(shown.ambiguities))
        faults["offsetMismatch"] = offset_faults(shown, texts, case["segments"])
        faults["wrongNumbers"] = sum((numbers(output) - numbers(gold)).values())
        text, faults["duplicateCommits"], faults["missingCommits"] = stream(case)
        faults["streamMismatch"] = int(text != output)
        group = groups.setdefault(case["category"], Counter())
        if certain:
            good = output == gold and not shown.ambiguities and not faults["offsetMismatch"]
            group.update(deterministic=1, deterministicRight=int(good))
            total.update(deterministic=1, deterministicRight=int(good))
            total["legacyRight"] += join_transcript(texts) == gold
        else:
            offered: dict[str, set[str]] = {}
            for item in shown.ambiguities:
                offered.setdefault(item.kind, set()).update(item.candidates)
            good = output == gold and all(set(a["candidates"]) <= offered.get(a["kind"], set()) for a in case["expectedAmbiguities"])
            merged = any(wanted[i] == " " and got[i] == "" for a in case["expectedAmbiguities"] for i in inside(texts, a))
            faults["ambiguityMisrewritten"] = int(not good and bool(merged or faults["changedCharacters"]))
            group.update(ambiguous=1, ambiguityPreserved=int(good))
            total.update(ambiguous=1, ambiguityPreserved=int(good))
        total.update(faults)
        if not good or any(faults.values()):
            failed.append(case["id"])
    total["missedAmbiguity"] = total["ambiguous"] - total["ambiguityPreserved"] - total["ambiguityMisrewritten"]
    result = {"cases": len(cases), **{name: total[name] for name in ("deterministic", "ambiguous", "ambiguityPreserved")},
              "deterministicAccuracy": round(total["deterministicRight"] / total["deterministic"], 4),
              "ambiguityRecall": round(total["ambiguityPreserved"] / total["ambiguous"], 4),
              **{name: total[name] for name in MUST_BE_ZERO},
              "joinTranscriptAccuracy": round(total["legacyRight"] / total["deterministic"], 4),
              "failed": failed[:20],
              "categories": {name: {key: group[key] for key in (
                  "deterministic", "deterministicRight", "ambiguous", "ambiguityPreserved") if key in group}
                  for name, group in groups.items()}}
    result["passed"] = result["deterministicAccuracy"] >= 0.99 and not any(result[name] for name in MUST_BE_ZERO)
    return result


# Splits: a written number is cut, so the right display is known before the formatter runs.

WORDS = ("好的", "我们", "今天", "可以", "hello", "ready", "please", "open")


def written(rng: random.Random) -> tuple[str, list[str], bool]:
    """A kind of number, its pieces, and whether a mark at the end of a final leaves it open."""
    a, two = rng.randint(1, 999), f"{rng.randint(0, 59):02}"
    kind = rng.choice(("decimal", "grouped", "time", "code", "date", "percent", "counter", "neighbors", "stop"))
    if kind == "decimal":
        tail = str(rng.randint(0, 999))
        return kind, rng.choice(([f"{a}", f".{tail}"], [f"{a}", ".", tail])), False
    if kind == "grouped":
        rest = f"{rng.randint(0, 999):03}"
        return kind, rng.choice(([f"{a},{rest}", f".{two}"], [f"{a}", f",{rest}.{two}"], [f"{a}", ",", rest, ".", two])), False
    if kind == "time":
        hour = str(rng.randint(0, 23))
        return kind, rng.choice(([hour, f":{two}"], [hour, ":", two], [hour, f":{two}", ":30"])), False
    if kind == "code":
        name, digits = "".join(rng.choices("ABCKRX", k=rng.randint(1, 3))), f"0{rng.randint(0, 999)}"
        return kind, rng.choice(([name, f"-{digits}"], [f"{name}-", digits], [name, "-", digits])), False
    if kind == "date":
        mark, month, day = rng.choice("-/"), f"{rng.randint(1, 12):02}", f"{rng.randint(1, 28):02}"
        return kind, rng.choice((["2026", f"{mark}{month}{mark}{day}"], [f"2026{mark}{month}", f"{mark}{day}"],
                                 ["2026", mark, month, mark, day])), False
    if kind == "percent":
        return kind, [rng.choice((str(a), f"{a}.5")), "%"], False
    if kind == "counter":
        return kind, rng.choice((["第", str(a), "页"], [f"第{a}", "章"], ["第", f"{a}条"])), False
    if kind == "neighbors":
        return kind, [str(a), two], True
    return kind, [f"{a}.", two], True


def splits(count: int) -> list[dict]:
    rng, cases = random.Random(SEED), []
    for number in range(count):
        kind, pieces, never = written(rng)
        evidence = rng.choice(("continuous", "continuous", "boundary", "unknown"))
        merges = evidence == "continuous" and not never
        parts = [text for piece in pieces for text in (piece, "" if merges else " ")][:-1]
        before, after = rng.choice(WORDS), rng.choice(WORDS)
        texts, display = list(pieces), "".join(parts)
        if rng.random() < 0.5:  # The words are finals of their own, or stand in the same final as the number.
            texts, display = [before, *texts, after], join_transcript([before, display, after])
        else:
            texts[0], texts[-1] = f"{before} {texts[0]}", f"{texts[-1]} {after}"
            display = f"{before} {display} {after}"
        ambiguity = {"neighbors": "numeric-adjacency", "stop": "decimal-vs-sentence-period"}.get(kind)
        if not merges and not never and kind not in ("percent", "counter"):  # There only a space is open.
            ambiguity = "time-gap-boundary" if evidence == "boundary" else "missing-continuity"
        cases.append({
            "id": f"split-{number:05}", "category": f"{kind}, {evidence}", "locale": "preserve",
            "segments": [{"text": text, "continuity": evidence} for text in texts], "expectedRawSegments": texts,
            "expectedDisplay": display, "isDeterministic": ambiguity is None,
            "expectedAmbiguities": [{"kind": ambiguity, "candidates": ["".join(pieces)]}] if ambiguity else [],
        })
    return cases


def corpus(_args) -> dict:
    return evaluate(json.loads(CORPUS.read_text(encoding="utf-8"))["cases"])


def random_splits(args) -> dict:
    return {"seed": SEED, **evaluate(splits(args.splits))}


# Stream


def recording(seconds: int, rng: random.Random):
    """Events of a recording, and for each commit: its text, the right separator before it, and if a number stays open.

    Speech, pauses with a silence commit, cuts and pauses inside a number, partials that are rewritten, repeated finals,
    gaps, a lost connection, and events of an older recording.
    """
    at, index, joined, last = 0, 0, False, ""
    carried = None  # The second half of a number that a cut went through.

    def line(name, /, **more):
        return {"type": name, "recordingId": "stream", **more}

    while at < seconds * SAMPLE_RATE:
        size = rng.randint(SAMPLE_RATE, 9 * SAMPLE_RATE)
        word, value = rng.choice(WORDS), f"{rng.randint(1, 999)}.{rng.randint(0, 99):02}"
        head, _, tail = value.partition(".")
        chance = rng.random() if carried is None else 1
        forced, paused = chance < 0.25, 0.25 <= chance < 0.3  # Both cut the number. Only the first proves that it goes on.
        text = f"{carried} {word}" if carried else f"{word} {head}" if forced or paused else f"{word} {value} {rng.choice(WORDS)}"
        span = {"segmentIndex": index, "startSample": at, "endSample": at + size}
        for revision in range(rng.randint(1, 5)):
            guess = text[: 2 + 3 * revision] + rng.choice(("", "1", "？"))
            yield line("transcript", **span, revision=revision, text=guess, isFinal=False), None
        final = line("transcript", **span, revision=9, text=text, isFinal=True, kind="speech", forced=forced)
        separator = "" if joined or not last else join_transcript([last, text])[len(last): -len(text)]
        yield final, (text, separator, paused)
        if rng.random() < 0.3:
            yield {**final, "revision": rng.choice((9, 12)), "text": rng.choice((text, "changed 5"))}, None
        if rng.random() < 0.02:
            yield {**final, "recordingId": "older", "segmentIndex": index + 1, "text": "older 7"}, None
        at, index, last, joined, carried = at + size, index + 1, text, forced, f".{tail}" if forced or paused else None
        if forced:
            continue
        if rng.random() < 0.03:
            yield line("error", recoverable=True, reason="offline"), None
            yield line("resume"), None
        kind = "gap" if rng.random() < 0.05 else "silence"
        size = rng.randint(SAMPLE_RATE // 7, 4 * SAMPLE_RATE)
        span = {"segmentIndex": index, "startSample": at, "endSample": at + size}
        yield (line("gap", **span, reason="overrun") if kind == "gap"
               else line("transcript", **span, revision=0, text="", isFinal=True, kind="silence", forced=False)), ("", "", False)
        at, index = at + size, index + 1


def stream(args) -> dict:
    """The session of a host that stores what push returns. Keeps digests, so that only the session can grow."""
    session = TranscriptDisplaySession("stream", collect_text=False)
    raw, shown, wanted_raw, wanted = (hashlib.sha256() for _ in range(4))
    counts: Counter = Counter()
    waits, points, tail, next_index = array("d", bytes(8 * 20_000)), [], 0, 0  # All of it now: a list would grow.
    sample_every, point = 600 * SAMPLE_RATE, 600 * SAMPLE_RATE

    def keep(chunk) -> None:
        nonlocal next_index
        raw.update(chunk.raw_text.encode())
        shown.update(chunk.display_text.encode())
        for span in chunk.spans:
            counts["duplicateCommits"] += int(span.source_segment_id) < next_index
            counts["missingCommits"] += int(span.source_segment_id) > next_index
            next_index = int(span.source_segment_id) + 1
        counts["ambiguities"] += len(chunk.ambiguities)

    def measure(at: int) -> None:
        gc.collect()
        points.append({"minute": round(at / SAMPLE_RATE / 60), "tracedKb": round(tracemalloc.get_traced_memory()[0] / 1024, 1),
                       "rssMb": memory_mb()})

    commits, end = 0, 0
    tracemalloc.start()
    for event, commit in recording(round(args.hours * 3600), random.Random(SEED)):
        begin = time.perf_counter()
        result = session.push(event)
        waits[counts["events"] % len(waits)] = 1000 * (time.perf_counter() - begin)
        counts["events"] += 1
        counts[f"{event['type']}s" if event["type"] != "transcript" else "finals" if event["isFinal"] else "partials"] += 1
        counts["repeatsRefused"] += result.reason == "stale-or-duplicate"
        counts["otherRecordingRefused"] += result.reason == "recording-mismatch"
        if commit:
            commits += 1
            counts["wrongStatus"] += result.status != "accepted"
            counts["pausesInNumbers"] += commit[2]
            counts["forcedCuts"] += event.get("forced") is True
            wanted_raw.update(commit[0].encode())
            wanted.update((commit[1] + commit[0]).encode())
        elif event["type"] == "transcript" and event["isFinal"]:
            counts["wrongStatus"] += result.status != "ignored"
        if result.settled:
            keep(result.settled)
        if counts["events"] % 50 == 0:
            state = session.state()
            tail = max(tail, len(state.committed.spans))
        end = max(end, event.get("endSample", 0))
        if end >= point:
            measure(end)
            point += sample_every
    rest = session.push({"type": "end", "recordingId": "stream", "state": "completed", "segments": commits}).settled
    if rest:
        keep(rest)
    state = session.state()
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    first = next((p for p in points if p["minute"] >= args.hours * 15), points[0])
    growth = round(points[-1]["tracedKb"] - first["tracedKb"], 1)
    faults = {"duplicateCommits": counts["duplicateCommits"], "missingCommits": counts["missingCommits"] + abs(commits - state.commits),
              "changedRawText": int(raw.digest() != wanted_raw.digest()), "wrongDisplay": int(shown.digest() != wanted.digest()),
              "wrongAmbiguities": abs(counts["pausesInNumbers"] - counts["ambiguities"]), "wrongStatus": counts["wrongStatus"]}
    return {"sample_origin": "synthetic", "realSpeed": False, "simulatedHours": args.hours, "state": state.status, "commits": state.commits,
            "gaps": state.gaps, "droppedPartials": state.dropped_partials,
            **{name: counts[name] for name in ("events", "finals", "partials", "forcedCuts", "pausesInNumbers", "errors", "repeatsRefused",
                                               "otherRecordingRefused", "ambiguities")},
            "longestTail": tail, "pushMs": times(list(waits[: counts["events"]])),
            "memory": {"tracedPeakKb": round(peak / 1024, 1), "tracedGrowthKb": growth, "limitKb": GROWTH_KB,
                       "comparedFromMinute": first["minute"], "points": points},
            "faults": faults, "passed": not any(faults.values()) and state.status == "completed" and growth <= GROWTH_KB}


# Parity with TypeScript


NODE = """
import { readFileSync } from "node:fs"
import { pathToFileURL } from "node:url"
const m = await import(pathToFileURL(process.argv[1]))
const range = (text, r) => ({ start: m.toCodePointOffset(text, r.start), end: m.toCodePointOffset(text, r.end) })
const move = (d, x) => ({ ...x, raw: range(d.rawText, x.raw), display: range(d.displayText, x.display) })
const shown = d => d && { ...d, spans: d.spans.map(s => move(d, s)), ambiguities: d.ambiguities.map(a => ({
  ...a, rawRange: range(d.rawText, a.rawRange), displayRange: range(d.displayText, a.displayRange) })) }
const size = text => [...text].length
const out = []
for (const { segments, events, options, ranges } of JSON.parse(readFileSync(0, "utf8"))) {
  if (segments) {
    const d = m.formatTranscriptDisplay(segments, options)
    const at = (text, offset) => m.toUtf16Offset(text, Math.min(offset, size(text)))
    out.push([shown(d), ranges.flatMap(([a, b]) => [
      move(d, m.mapRawToDisplay(d, at(d.rawText, a), at(d.rawText, b))),
      move(d, m.mapDisplayToRaw(d, at(d.displayText, a), at(d.displayText, b)))])])
    continue
  }
  const s = m.createTranscriptDisplaySession(options), log = []
  const collect = options.collectText !== false
  // Verify native cumulative UTF-16 offsets first, then convert to cumulative code-point offsets for parity.
  let rawU16 = 0, displayU16 = 0, rawCp = 0, displayCp = 0
  const checkOffsets = (c, u16Raw, u16Display, cpRaw, cpDisplay) => {
    if (c.rawOffset !== u16Raw || c.displayOffset !== u16Display) {
      return { ...shown(c), rawOffset: ["u16-mismatch", c.rawOffset, u16Raw],
        displayOffset: ["u16-mismatch", c.displayOffset, u16Display] }
    }
    return { ...shown(c), rawOffset: cpRaw, displayOffset: cpDisplay }
  }
  const chunk = c => {
    if (!c) return null
    const fixed = checkOffsets(c, rawU16, displayU16, rawCp, displayCp)
    rawU16 += c.rawText.length; displayU16 += c.displayText.length
    rawCp += size(c.rawText); displayCp += size(c.displayText)
    return fixed
  }
  for (const event of events) {
    const result = s.push(event), settled = chunk(result.settled), state = s.state()
    const committed = collect
      ? checkOffsets(state.committed, 0, 0, 0, 0)
      : checkOffsets(state.committed, rawU16, displayU16, rawCp, displayCp)
    log.push([{ ...result, settled }, { ...state, committed, partial: shown(state.partial) }])
  }
  log.push(chunk(s.cancel()))
  out.push(log)
}
process.stdout.write(JSON.stringify(out))
"""


def wire(value, skip=()):
    """Dataclasses as the objects of TypeScript. An absent field and null are the same here."""
    if dataclasses.is_dataclass(value):
        value = {f.name.split("_")[0] + "".join(map(str.title, f.name.split("_")[1:])): getattr(value, f.name)
                 for f in dataclasses.fields(value)}
    if isinstance(value, dict):
        return {key: wire(item) for key, item in value.items() if item is not None and key not in skip}
    return [wire(item) for item in value] if isinstance(value, (list, tuple)) else value


def random_events(rng: random.Random, segments: list[dict]) -> list[dict]:
    named, events = rng.random() < 0.3, []
    for i, segment in enumerate(segments):
        key = {"segmentId": f"k{i}"} if named else {"segmentIndex": i}
        base = {k: v for k, v in segment.items() if k not in ("segmentIndex", "segmentId")}
        if rng.random() < 0.9:
            base.pop("recordingId", None)
        if segment.get("kind") == "gap" and not named:
            events.append({**base, **key, "type": "gap"})
            continue
        final = {**base, **key, "type": "transcript", "revision": rng.choice((0, 2, 3)), "isFinal": True}
        events += ({**final, "revision": r, "isFinal": False, "text": segment["text"][: r + 1]} for r in range(rng.randint(0, 2)))
        events.append(final)
        for share, event in ((0.2, {**final, "revision": 9}), (0.05, {"type": "error", "recoverable": rng.random() < 0.9}),
                             (0.08, {"type": "resume"}), (0.03, {"type": "end", "segments": rng.choice((None, len(segments), i))}),
                             (0.03, {"type": "end"}), (0.03, {"type": "end", "segments": len(segments)})):
            if rng.random() < share:
                events.append(event)
    for _ in range(rng.choice((0, 0, 2, 5))):
        a, b = rng.randrange(len(events)), rng.randrange(len(events))
        events[a], events[b] = events[b], events[a]
    return events


def parity(args) -> dict:
    from test_display import random_segments

    rng = random.Random(SEED)
    items: list[dict] = [{"segments": case["segments"], "options": {"locale": case["locale"]}, "ranges": [[0, 3], [1, 2], [2, 2]]}
                         for case in json.loads(CORPUS.read_text(encoding="utf-8"))["cases"]]
    known = len(items)
    for _ in range(args.parity_inputs):
        items.append({"segments": random_segments(rng, rng.choice((3, 9, 20))), "options": {"locale": rng.choice(LOCALES)},
                      "ranges": [sorted((rng.randrange(16), rng.randrange(16))) for _ in range(4)]})
    for _ in range(args.parity_inputs // 5):
        options = {"locale": rng.choice(LOCALES), "collectText": rng.random() < 0.5, "maxSegments": rng.choice((2, 4096, 4096))}
        items.append({"events": random_events(rng, random_segments(rng, 20)), "options": options})
    # The limit of the tail: 64 commits that could all still grow.
    for text in ("1", "３", "a-", "3。"):
        items.append({"events": [{"type": "transcript", "segmentIndex": i, "revision": 0, "isFinal": True, "text": text,
                                  "continuity": "continuous"} for i in range(150)], "options": {}})
    # ASCII: the encoding of a pipe depends on the machine.
    done = subprocess.run([args.node, "--input-type=module", "-e", NODE, os.path.abspath(args.parity_node)],
                          input=json.dumps(items).encode(), stdout=subprocess.PIPE, check=True)
    differences, pushes = [], 0
    for i, (item, theirs) in enumerate(zip(items, json.loads(done.stdout), strict=True)):
        options = item["options"]
        if "segments" in item:
            shown = format_transcript_display(item["segments"], **options)
            sizes = len(shown.raw_text), len(shown.display_text)
            ours: list = [shown, [convert(shown, min(a, size), min(b, size)) for a, b in item["ranges"]
                                  for convert, size in zip((map_raw_to_display, map_display_to_raw), sizes)]]
        else:
            session = TranscriptDisplaySession(locale=options.get("locale", "preserve"), collect_text=options.get("collectText", True),
                                               max_segments=options.get("maxSegments", 4096))
            ours = []
            for event in item["events"]:
                result, state = session.push(event), session.state()
                ours.append([result, state])
                pushes += 1
            ours.append(session.cancel())
        if wire(ours) != wire(theirs):
            differences.append(i)
    return {"seed": SEED, "corpus": known, "randomInputs": args.parity_inputs, "streams": len(items) - known - args.parity_inputs,
            "pushes": pushes, "different": len(differences), "firstDifferent": [items[i] for i in differences[:2]],
            "passed": not differences}


SUITES = {"stream": stream, "corpus": corpus, "splits": random_splits}  # The stream first: memory that others used hides growth.


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", help=f"names with commas: {', '.join(SUITES)}")
    parser.add_argument("--json", action="store_true", help="accepted for scripts: the output is always JSON")
    parser.add_argument("--splits", type=int, default=5000)
    parser.add_argument("--hours", type=float, default=HOURS, help="simulated length of the stream")
    parser.add_argument("--parity-node", metavar="FILE", help="dist/display.js to compare with, instead of the suites")
    parser.add_argument("--parity-inputs", type=int, default=5000)
    parser.add_argument("--node", default="node", help="the Node command for --parity-node")
    args = parser.parse_args()
    names = args.only.split(",") if args.only else [] if args.parity_node else list(SUITES)
    if set(names) - set(SUITES) or args.splits < 100 or args.parity_inputs < 0 or not 1 <= args.hours <= 24:
        parser.error("unknown suite, or a number out of range: 100 splits or more, 1 to 24 hours")
    result: dict = {"python": platform.python_version(), "machine": platform.platform(), "sample_origin": "synthetic",
                    "note": "Labels and rules have one author. 100% shows that the code follows the contract, not that it suits real speech."}
    for name in names:
        result[name] = SUITES[name](args)
    if args.parity_node:
        result["parity"] = parity(args)
    result["passed"] = all(value["passed"] for value in result.values() if isinstance(value, dict))
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return int(not result["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
