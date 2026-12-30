"""Display text of finals: the raw text with other white space where two segments meet, and nothing else.

    from local_voice_runtime import format_transcript_display

    shown = format_transcript_display(commits)
    shown.display_text      # "3.14" also when a forced cut fell between "3" and ".14"
    shown.ambiguities       # numbers and codes with more than one reading, each with its candidates

A separator is "" only where the text and the evidence prove that a number or a code goes on. No character is
changed, so a digit cannot be wrong; only a space can be. `join_transcript` stays as it is.

Offsets are positions in `str`, which are code points. No I/O, no clock, no threads, no log.
src/display.ts has the same rules: change both.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from math import isfinite
from typing import Literal, Union

from .contracts import Commit, is_cjk

DisplayContinuity = Literal["continuous", "boundary", "unknown"]
DisplayLocale = Literal["preserve", "zh", "en"]
DisplayAmbiguityKind = Literal[
    "decimal-vs-sentence-period",
    "id-vs-subtraction",
    "leading-zero-id-or-date",
    "time-gap-boundary",
    "missing-continuity",
    "numeric-adjacency",
    "fullwidth-numeric-punctuation",
]
TimestampStatus = Literal["complete", "partial", "missing"]
DisplaySessionStatus = Literal["recording", "paused", "completed", "failed", "cancelled", "revoked"]

MAX_CONTINUOUS_GAP_MS = 160  # LiveOptions.speculate_ms: the shortest silence that the runtime acts on.
MAX_TAIL_SEGMENTS = 64
MAX_OPEN_SEGMENTS = 4096
_CONTEXT_CHARS = 32
_SAFE_INTEGER = 2**53 - 1  # The largest index that a receiver in JavaScript can count.


@dataclass(frozen=True)
class DisplayRange:
    """Half open."""

    start: int
    end: int


@dataclass(frozen=True)
class DisplayTimeRange:
    start_ms: float
    end_ms: float


@dataclass(frozen=True)
class DisplaySegment:
    text: str
    segment_id: str | None = None
    segment_index: int | None = None
    recording_id: str | None = None
    kind: Literal["speech", "silence", "gap"] | None = None
    start_sample: int | None = None  # 16 kHz.
    end_sample: int | None = None
    start_ms: float | None = None
    end_ms: float | None = None
    timestamps: DisplayTimeRange | None = None
    continuity: DisplayContinuity | None = None  # The border before this segment.
    forced: bool | None = None  # As on Commit: cut at the length limit, not at a pause.


@dataclass(frozen=True)
class DisplaySpan:
    index: int  # Position in the input.
    source_segment_id: str  # segment_id, else the segment_index, else "#" and the position.
    raw: DisplayRange
    display: DisplayRange  # As long as raw.
    time_range: DisplayTimeRange | None  # None: the input had no usable range. It is never guessed.
    locatable: bool
    continuity: DisplayContinuity | None  # None: the first text, or no text.


@dataclass(frozen=True)
class DisplayAmbiguity:
    """The identity of a number or a code is open. A space alone is none."""

    kind: DisplayAmbiguityKind
    raw_range: DisplayRange
    display_range: DisplayRange
    source_indexes: tuple[int, ...]
    source_segment_ids: tuple[str, ...]
    raw_text: str
    display_text: str
    candidates: tuple[str, ...]  # Two or more. The first is display_text.


@dataclass(frozen=True)
class TranscriptDisplay:
    raw_text: str  # The texts without anything between them.
    display_text: str
    spans: tuple[DisplaySpan, ...]  # One for each segment, also for an empty one.
    ambiguities: tuple[DisplayAmbiguity, ...]
    timestamp_status: TimestampStatus  # Of the segments with text.


@dataclass(frozen=True)
class SettledDisplay(TranscriptDisplay):
    """A chunk. It starts with its own separator, and its ranges start at 0.

    Add the offsets, and the display_text of all chunks is the full display.
    """

    raw_offset: int = 0
    display_offset: int = 0
    first_index: int = 0  # Commits before this chunk.


@dataclass(frozen=True)
class DisplayMapping:
    raw: DisplayRange
    display: DisplayRange
    source_indexes: tuple[int, ...]
    source_segment_ids: tuple[str, ...]


@dataclass(frozen=True)
class TranscriptDisplayPushResult:
    status: Literal["accepted", "ignored", "backpressure"]
    settled: SettledDisplay | None = None
    reason: Literal["invalid", "recording-mismatch", "terminal", "paused", "stale-or-duplicate"] | None = None
    segment_index: int | None = None  # Backpressure only: the commit that the session waits for.
    max_segments: int | None = None


@dataclass(frozen=True)
class TranscriptDisplayState:
    recording_id: str | None
    status: DisplaySessionStatus
    committed: SettledDisplay  # With collect_text all commits, otherwise those that are not settled yet.
    partial: TranscriptDisplay | None  # Show committed.display_text + partial.display_text.
    commits: int
    gaps: int
    dropped_partials: int


# Input


@dataclass(frozen=True)
class _Segment:
    text: str
    id: str | None = None
    index: int | None = None
    recording: str | None = None
    kind: str | None = None
    time: DisplayTimeRange | None = None
    continuity: DisplayContinuity | None = None
    forced: bool | None = None

    def source(self, position: int) -> str:
        if self.id is not None:
            return self.id
        return f"#{position}" if self.index is None else str(self.index)


def _well_formed(text: str) -> str:
    try:
        text.encode()
    except UnicodeEncodeError:
        return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    return text


def _offset(value: object) -> int | None:
    """A whole number of 0 or more. JSON may write it as 3.0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= _SAFE_INTEGER:
        return None
    return int(value) if value == int(value) else None


def _time(start: object, end: object, per_ms: int = 1) -> DisplayTimeRange | None:
    for value in (start, end):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
    try:
        if not (isfinite(start) and isfinite(end) and 0 <= start <= end):  # type: ignore[arg-type, operator]
            return None
    except OverflowError:  # An int that no float can hold.
        return None
    return DisplayTimeRange(start / per_ms, end / per_ms)  # type: ignore[operator]


def _id(value: object) -> str | None:
    """An ID is never repaired: two bad ones would become the same."""
    return value if isinstance(value, str) and value and _well_formed(value) == value else None


_FIELDS = (
    "type", "recordingId", "segmentIndex", "segmentId", "revision", "text", "kind", "isFinal", "state", "segments",
    "recoverable", "continuity", "forced", "startSample", "endSample", "startMs", "endMs", "timestamps",
)  # fmt: skip
_ABSENT = object()


def _read(raw: Mapping[str, object]) -> dict[str, object]:
    """Reads each field once, before anything changes. A mapping of the host can raise, or call the session.

    A field that raises counts as malformed. What it raised could hold text, so it goes no further.
    """
    out: dict[str, object] = {}
    for name in _FIELDS:
        try:
            value = raw.get(name, _ABSENT)
            if isinstance(value, Mapping):
                value = {key: value.get(key) for key in ("startMs", "endMs")}
        except Exception:
            value = None
        if value is not _ABSENT:
            out[name] = value
    return out


def _segment(raw: object) -> _Segment:
    """Only the text is needed. A malformed optional field counts as absent, and never costs the text."""
    if isinstance(raw, str):
        return _Segment(_well_formed(raw))
    if isinstance(raw, Commit):
        return _Segment(
            _well_formed(raw.text), None, _offset(raw.index), None, raw.kind,
            _time(raw.start_sample, raw.end_sample, 16), None, raw.forced,
        )  # fmt: skip
    if isinstance(raw, DisplaySegment):
        get = {
            "text": raw.text, "segmentId": raw.segment_id, "segmentIndex": raw.segment_index,
            "recordingId": raw.recording_id, "kind": raw.kind, "startSample": raw.start_sample,
            "endSample": raw.end_sample, "startMs": raw.start_ms, "endMs": raw.end_ms,
            "timestamps": raw.timestamps, "continuity": raw.continuity, "forced": raw.forced,
        }.get  # fmt: skip
    elif isinstance(raw, Mapping):
        get = _read(raw).get
    else:
        raise TypeError("Expected a segment to be a string, a DisplaySegment, a Commit or a mapping")
    text, kind, continuity, forced, stamps, recording = (
        get(key) for key in ("text", "kind", "continuity", "forced", "timestamps", "recordingId")
    )
    if not isinstance(text, str):
        raise TypeError("Expected the text of a segment to be a string")
    time = _time(get("startSample"), get("endSample"), 16) or _time(get("startMs"), get("endMs"))
    if time is None and isinstance(stamps, Mapping):
        time = _time(stamps.get("startMs"), stamps.get("endMs"))
    elif time is None and isinstance(stamps, DisplayTimeRange):
        time = _time(stamps.start_ms, stamps.end_ms)
    return _Segment(
        _well_formed(text),
        _id(get("segmentId")),
        _offset(get("segmentIndex")),
        recording if isinstance(recording, str) else None,
        kind if kind in ("speech", "silence", "gap") else None,
        time,
        continuity if continuity in ("continuous", "boundary", "unknown") else None,
        forced if isinstance(forced, bool) else None,
    )


# Characters. Every class is written out: \d, \s and str.isdigit() mean other sets here than in JavaScript.

_FULL = "".join(map(chr, (*range(0xFF10, 0xFF1A), *range(0xFF21, 0xFF3B), *range(0xFF41, 0xFF5B)))) + "．：／－％"
_FOLD = str.maketrans(_FULL, "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz.:/-%")
_DIGITS = frozenset("0123456789")
_ALNUM = _DIGITS | frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")
_SUFFIX = _ALNUM | frozenset(".,:/-。，")  # What a number or a code can still grow from.
_SPACE = frozenset("\t\n\v\f\r \xa0\u1680\u2028\u2029\u202f\u205f\u3000\ufeff" + "".join(map(chr, range(0x2000, 0x200B))))
_COUNTERS = frozenset(
    "个個件页頁张張本条條次章节節名位人只隻台臺辆輛篇层層楼樓岁歲元块塊角度天周週年月日号號时時点點分秒期册份组組家项項倍种種步"
)
_WIDE_CLOSING = frozenset("。．，、；：！？）】》」』〉〕％")
_WIDE_NO_PCT = _WIDE_CLOSING - {"％"}
_SIGNED_DIGIT = re.compile(r"[+\-＋]?[0-9]")
_CLOSING = _WIDE_CLOSING | frozenset(".,!?;:)]}”’…")
_WIDE_OPENING = frozenset("（【《「『〈〔")
_OPENING = _WIDE_OPENING | frozenset("([{“‘")

_COMMA = re.compile("(?<=[0-9])，(?=[0-9])")
_RUN = re.compile("(?:(?<![0-9A-Za-z])-)?[0-9A-Za-z]+(?:[.,:/-][0-9A-Za-z]+)*")
_WIDE_PERIOD = re.compile("(?<![0-9])[0-9]+。[0-9]+")  # Without the look back, a long number takes quadratic time.
_LETTER = re.compile("[A-Za-z]")
_ONE_OR_TWO = re.compile("[0-9]{1,2}")
_YEAR = re.compile("(?:^|[^0-9])[0-9]{4}年$")
_MONTH = re.compile("(?:^|[^0-9])[0-9]{1,2}月$")
_HOUR = re.compile("(?:^|[^0-9])[0-9]{1,2}[点點时時]$")

_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)*|[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?|[vV][0-9]+(?:\.[0-9]+)*")
_CLOCK = re.compile("([0-9]{1,2}):[0-5][0-9](?::[0-5][0-9])?")
_DATE = re.compile("[0-9]{4}([-/])([0-9]{1,2})\\1([0-9]{1,2})")
_CODE = re.compile("[A-Z]{1,4}[0-9]{0,4}(?:-[A-Z0-9]+)+")
_SHORT_DATE = re.compile("([0-9]{2})[-/]([0-9]{2})")
_DIGIT_CODE = re.compile("[0-9]+(?:-[0-9]+)+")
_PLAIN_MINUS = re.compile("[0-9]+-[0-9]+|[a-z]-[0-9]+")


def _shape(body: str) -> str:
    """What a run is, without its leading minus. A leading zero is the evidence that a hyphen is no minus."""
    if _NUMBER.fullmatch(body):
        return "number"
    if (clock := _CLOCK.fullmatch(body)) and int(clock[1]) <= 24:
        return "number"
    if (date := _DATE.fullmatch(body)) and 1 <= int(date[2]) <= 12 and 1 <= int(date[3]) <= 31:
        return "number"
    if _CODE.fullmatch(body) and re.search("-0[0-9]", body):
        return "number"
    if (short := _SHORT_DATE.fullmatch(body)) and "0" in (short[1][0], short[2][0]):
        low, high = sorted((int(short[1]), int(short[2])))
        if 1 <= low <= 12 and high <= 31:
            return "date-like"
    if _DIGIT_CODE.fullmatch(body) and any(len(part) > 1 and part[0] == "0" for part in body.split("-")):
        return "number"
    return "hyphen" if "-" in body else "none"


def _legacy(before: str, after: str) -> str:
    """The separator of join_transcript."""
    return "" if is_cjk(before) and is_cjk(after) else " "


# Evidence


class _Link:
    """What is known between the last text and the next one. Bounded: skipped segments are merged."""

    __slots__ = ("last", "boundary", "unknown", "jump", "index")

    def __init__(self) -> None:
        self.last: _Segment | None = None
        self.boundary = self.unknown = self.jump = False
        self.index: int | None = None  # Of the neighbor before.

    def copy(self) -> _Link:
        other = _Link()
        for name in self.__slots__:
            setattr(other, name, getattr(self, name))
        return other

    def skip(self, segment: _Segment) -> None:
        self.boundary |= segment.kind in ("gap", "silence") or segment.continuity == "boundary"
        self.unknown |= segment.continuity == "unknown"
        self._step(segment)

    def text(self, segment: _Segment) -> None:
        self.last = replace(segment, text="")
        self.boundary = self.unknown = self.jump = False
        self.index = segment.index

    def _step(self, segment: _Segment) -> None:
        if self.index is not None and segment.index is not None and segment.index != self.index + 1:
            self.jump = True
        self.index = segment.index

    def evidence(self, after: _Segment, max_gap: float) -> DisplayContinuity | None:
        before = self.last
        if before is None:
            return None
        if self.boundary or before.recording != after.recording:
            return "boundary"
        if self.unknown:
            return "unknown"
        if after.continuity is not None:
            return after.continuity
        p, s = before.time, after.time
        if before.forced is False or (p and s and s.start_ms - p.end_ms > max_gap):
            return "boundary"
        if self.jump or (self.index is not None and after.index is not None and after.index != self.index + 1):
            return "unknown"
        if p is None or s is None:
            return "continuous" if before.forced else "unknown"
        return "unknown" if s.start_ms < p.end_ms else "continuous"


class _Context:
    """What the separator before a segment needs from everything that is already settled."""

    __slots__ = ("link", "raw", "display", "digit", "number", "whole", "before", "cut")

    def __init__(self) -> None:
        self.link = _Link()
        self.raw = self.display = ""  # The last characters.
        self.digit = False  # The last character that is no white space is a digit.
        self.number = False  # It ends with a number.
        self.whole = False  # And that number has no space inside.
        self.before = ""  # What the display has before that number.
        self.cut = False  # Settled at the limit. Nothing goes on across the next border.


# Layout


class _Run:
    __slots__ = ("start", "end", "crossings", "loose", "number")

    def __init__(self, start: int, end: int, crossings: Sequence[int]) -> None:
        self.start, self.end, self.crossings = start, end, crossings
        self.loose = self.number = False


class _Layout:
    """The separator before each segment, and what is open. Ranges are positions in the text of `segments`."""

    def __init__(self, segments: Sequence[_Segment], context: _Context, locale: str, max_gap: float) -> None:
        self.segments, self._context, self._locale = segments, context, locale
        self.raw = raw = "".join(segment.text for segment in segments)
        self.folded = _COMMA.sub(",", raw.translate(_FOLD))
        self.starts: list[int] = []
        self.evidence: list[DisplayContinuity | None] = []
        self.separators = [""] * len(segments)
        self.runs: list[_Run] = []
        self.open: list[tuple[int, int, DisplayAmbiguityKind, tuple[str, ...]]] = []
        self._borders: list[int] = []  # Where a text starts, except the first of all.
        self._at: dict[int, DisplayContinuity] = {}  # Evidence of a border.
        self._texts: list[int] = []  # Segments with text.
        link, at = context.link.copy(), 0
        for i, segment in enumerate(segments):
            self.starts.append(at)
            if not segment.text:
                link.skip(segment)
                self.evidence.append(None)
                continue
            evidence = link.evidence(segment, max_gap)
            if evidence is not None and context.cut and not at:
                evidence = "unknown"
            self.evidence.append(evidence)
            if evidence is not None:
                self._at[at] = evidence
                self._borders.append(at)
            link.text(segment)
            self._texts.append(i)
            at += len(segment.text)
        self._find_runs()
        self._tight: dict[int, str] = {}
        for run in self.runs:
            self._decide(run)
        for match in _WIDE_PERIOD.finditer(self.folded):
            self.open.append((*match.span(), "decimal-vs-sentence-period", (match[0].replace("。", "."),)))
        self.open.sort(key=lambda item: item[:2])
        self._separate()

    def segment_at(self, position: int) -> int:
        """The segment with the character at this position."""
        return bisect_right(self.starts, position) - 1

    def _splits(self, border: int) -> bool:
        """Two words or a word and a number: no run goes across."""
        g = self.folded
        a, b = g[border - 1], g[border]
        if a not in _ALNUM or b not in _ALNUM or (a in _DIGITS and b in _DIGITS):
            return False
        if a not in "vV" or b not in _DIGITS:
            return True
        i = border - 1
        if i and g[i - 1] in _ALNUM and i not in self._at:
            return True
        while i and g[i - 1] in _SPACE:
            i -= 1
        return g[i - 1] in _DIGITS if i else self._context.digit

    def _find_runs(self) -> None:
        g = self.folded
        cuts = [0, *(b for b in self._borders if b and self._splits(b)), len(g)]
        for begin, end in zip(cuts, cuts[1:]):
            for match in _RUN.finditer(g[begin:end]):
                if not any(char in _DIGITS for char in match[0]):
                    continue
                start, stop = begin + match.start(), begin + match.end()
                if g[start] == "-":
                    floor, i = self.starts[self.segment_at(start)], start
                    while i > floor and g[i - 1] in _SPACE:
                        i -= 1
                    if floor < i < start and g[i - 1] in _DIGITS:
                        start += 1  # "10 -3": an operator.
                crossings = self._borders[bisect_right(self._borders, start) : bisect_left(self._borders, stop)]
                self.runs.append(_Run(start, stop, crossings))

    def _decide(self, run: _Run) -> None:
        g, crossings = self.folded, run.crossings
        text, raw = g[run.start : run.end], self.raw[run.start : run.end]
        minus = text[0] == "-"
        body = text[minus:]
        shape = _shape(body)
        run.number = not _LETTER.search(text)
        trailing = {
            b for b in crossings
            if g[b] in _DIGITS and g[b - 1] in ".,:" and b - 2 >= self.starts[self.segment_at(b - 1)] and g[b - 2] in _DIGITS
        }  # fmt: skip
        continuous = all(self._at[b] == "continuous" for b in crossings)
        by_evidence: DisplayAmbiguityKind = (
            "time-gap-boundary" if any(self._at[b] == "boundary" for b in crossings) else "missing-continuity"
        )
        kind: DisplayAmbiguityKind | None = None
        tight = False
        if any(g[b - 1] in _DIGITS and g[b] in _DIGITS for b in crossings):
            kind = "numeric-adjacency"
        elif shape != "none" and any(g[b - 1] == "." for b in trailing):
            kind = "decimal-vs-sentence-period"
        elif "，" in raw and not (
            shape == "number" and all(char > "\x7f" for char in raw) and (body.count(",") > 1 or "." in body)
        ):
            kind = "fullwidth-numeric-punctuation"
        elif shape != "none" and trailing:
            kind = "numeric-adjacency" if continuous else by_evidence
        elif not crossings:
            if minus:
                pass
            elif shape == "date-like":
                kind = "leading-zero-id-or-date"
            elif shape == "hyphen" and _PLAIN_MINUS.fullmatch(body):
                kind = "id-vs-subtraction"
        elif minus and run.start + 1 in self._at:
            kind = "id-vs-subtraction"
        elif shape == "hyphen":
            if not any("-" in g[b - 1 : b + 1] for b in crossings):
                return
            kind = "id-vs-subtraction"
        elif shape == "none":
            if not any(
                g[c] in ".,:/" and g[c - 1] in _DIGITS and g[c + 1] in _DIGITS
                for b in crossings if b not in trailing
                for c in (b - 1, b) if run.start < c < run.end - 1
            ):  # fmt: skip
                return
            kind = "numeric-adjacency"
        elif continuous:
            tight = True
            if shape == "date-like":
                kind = "leading-zero-id-or-date"
        else:
            kind = by_evidence
        run.loose = bool(crossings) and not tight
        for border in crossings:
            self._tight[border] = "" if tight else " "
        if kind is None:
            return
        more = []
        if kind == "id-vs-subtraction" and not minus:
            more.append("".join(f" {char} " if fold == "-" else char for char, fold in zip(raw, text)))
        if kind == "fullwidth-numeric-punctuation":
            more.append(raw.replace("，", ","))
        if shape == "date-like":
            more.append(text.translate({45: "/", 47: "-"}))
        self.open.append((run.start, run.end, kind, tuple(more)))

    def _separate(self) -> None:
        context = self._context
        starts = {run.start: run for run in self.runs if run.number and not run.loose}
        ends = {run.end: run for run in self.runs if run.number and not run.loose}
        self._shown = context.display  # The last characters of the display so far.
        position = 0
        for i in self._texts:
            text = self.segments[i].text
            if position in self._at:
                separator = self._tight.get(position)
                if separator is None:
                    separator = self._other(position, text, starts.get(position), ends.get(position))
                self.separators[i] = separator
                self._shown += separator
            self._shown = (self._shown + text)[-_CONTEXT_CHARS:]
            position += len(text)

    def shown_before(self, position: int) -> str:
        """The display character before the character at this position."""
        i = self.segment_at(position)
        if self.starts[i] == position and self.separators[i]:
            return " "
        return self.raw[position - 1] if position else self._context.raw[-1:]

    def whole(self, run: _Run) -> bool:
        return not any(self.separators[self.segment_at(border)] for border in run.crossings)

    def _other(self, border: int, text: str, right: _Run | None, left: _Run | None) -> str:
        """A border that no run decides. `left` ends here and `right` starts here."""
        context, first = self._context, text[0]
        last = self.raw[border - 1] if border else context.raw[-1]
        if context.cut and not border:
            both = last.translate(_FOLD) in _SUFFIX and first.translate(_FOLD) in _SUFFIX
            return " " if both else _legacy(last, first)
        if self._at[border] != "continuous":
            return _legacy(last, first)
        if last in _SPACE or first in _SPACE:
            return ""
        if (
            "\u0300" <= first <= "\u036f" or "\u20d0" <= first <= "\u20ff" or "\ufe00" <= first <= "\ufe0f"
            or "\U0001f3fb" <= first <= "\U0001f3ff" or first == "\u200d" or last == "\u200d"
        ):  # fmt: skip
            return ""
        number = left is not None if border else context.number
        if number and (first in _COUNTERS or first in "%％‰"):
            return ""
        if right is not None:
            if last == "第" or self._continues_date(self.folded[right.start : right.end]):
                return ""
            if is_cjk(last) and self.raw[right.end : right.end + 1] in _COUNTERS:
                if self._at.get(right.end, "continuous") == "continuous":
                    return ""
        if self._locale == "preserve":
            return _legacy(last, first)
        if (
            last in _OPENING or last in _WIDE_CLOSING or first in _WIDE_OPENING
            or (first in _CLOSING and text[1:2].translate(_FOLD) not in _ALNUM)
        ):  # fmt: skip
            return ""
        if self._locale == "zh":
            if right is not None and is_cjk(last):
                return ""
            if is_cjk(first) and number and (self.whole(left) if left is not None else context.whole):
                before = self.shown_before(left.start) if left is not None else context.before
                if not before or is_cjk(before):
                    return ""
        return _legacy(last, first)

    def _continues_date(self, number: str) -> bool:
        if not _ONE_OR_TWO.fullmatch(number):
            return False
        shown, value = self._shown.translate(_FOLD), int(number)
        return bool(
            (_YEAR.search(shown) and 1 <= value <= 12)
            or (_MONTH.search(shown) and 1 <= value <= 31)
            or (_HOUR.search(shown) and len(number) == 2 and value <= 59)
        )

    def tail_start(self) -> int:
        """The first segment whose separator, or whose ambiguity, can still change. len(segments) when none can."""
        g, h = self.folded, len(self.folded)
        while h and g[h - 1] in _SUFFIX:
            h -= 1
        if h == len(g):
            return len(self.segments)
        first = self.segment_at(h)
        spans = sorted([(run.start, run.end) for run in self.runs] + [item[:2] for item in self.open], reverse=True)
        moved = True  # A new start can cut the next match on its left.
        while moved:
            moved = False
            for start, end in spans:
                if start < self.starts[first] < end:
                    first, moved = self.segment_at(start), True
        return first

    def context_after(self, count: int) -> _Context:
        """The context for the segments after the first `count`."""
        old, new = self._context, _Context()
        new.link = old.link.copy()
        for segment in self.segments[:count]:
            (new.link.text if segment.text else new.link.skip)(segment)
        end = self.starts[count] if count < len(self.segments) else len(self.raw)
        if not end:
            for name in ("raw", "display", "digit", "number", "whole", "before", "cut"):
                setattr(new, name, getattr(old, name))
            return new
        new.raw = (old.raw + self.raw[:end])[-_CONTEXT_CHARS:]
        shown = "".join(sep + segment.text for sep, segment in zip(self.separators[:count], self.segments))
        new.display = (old.display + shown)[-_CONTEXT_CHARS:]
        i = end
        while i and self.folded[i - 1] in _SPACE:
            i -= 1
        new.digit = self.folded[i - 1] in _DIGITS if i else old.digit
        for run in reversed(self.runs):
            if run.end == end and run.number and not run.loose:
                new.number, new.whole, new.before = True, self.whole(run), self.shown_before(run.start)
            if run.end <= end:
                break
        return new

    def render(self, low: int, high: int, position: int, separators: Sequence[str] | None = None) -> TranscriptDisplay:
        """The segments from low to high as a display of their own. `position` is that of `low` in the recording."""
        separators = self.separators if separators is None else separators
        base = self.starts[low] if low < len(self.segments) else len(self.raw)
        pieces: list[str] = []
        spans: list[DisplaySpan] = []
        at = 0
        for i in range(low, high):
            segment = self.segments[i]
            if segment.text:
                pieces += separators[i], segment.text
                at += len(separators[i])
            start, size = self.starts[i] - base, len(segment.text)
            spans.append(
                DisplaySpan(
                    i - low, segment.source(position + i - low), DisplayRange(start, start + size),
                    DisplayRange(at, at + size), segment.time, segment.time is not None, self.evidence[i],
                )
            )  # fmt: skip
            at += size
        shown = "".join(pieces)
        raw = self.raw[base : base + (spans[-1].raw.end if spans else 0)]
        display = TranscriptDisplay(raw, shown, tuple(spans), (), _status(spans))
        found = []
        for start, end, kind, more in self.open:
            if not base <= start < base + len(raw):
                continue
            where = map_raw_to_display(display, start - base, end - base)
            text, source = shown[where.display.start : where.display.end], raw[where.raw.start : where.raw.end]
            found.append(
                DisplayAmbiguity(
                    kind, where.raw, where.display, where.source_indexes, where.source_segment_ids, source, text,
                    tuple(dict.fromkeys((text, source, *more))),
                )
            )  # fmt: skip
        return replace(display, ambiguities=tuple(found))


def _status(spans: Iterable[DisplaySpan]) -> TimestampStatus:
    found = {span.locatable for span in spans if span.raw.start < span.raw.end}
    return "missing" if True not in found else "partial" if False in found else "complete"


def _check_options(locale: object, max_continuous_gap_ms: object) -> None:
    if locale not in ("preserve", "zh", "en"):
        raise ValueError("Expected locale to be preserve, zh or en")
    if _time(max_continuous_gap_ms, max_continuous_gap_ms) is None:
        raise ValueError("Expected max_continuous_gap_ms to be a number of 0 or more")


def format_transcript_display(
    segments: Iterable[Union[str, DisplaySegment, Commit, Mapping[str, object]]],
    *,
    locale: DisplayLocale = "preserve",
    max_continuous_gap_ms: float = MAX_CONTINUOUS_GAP_MS,
) -> TranscriptDisplay:
    """The display of finals, in the order given. Strings, commits, and mappings with the wire keys can be mixed.

    Without evidence that speech went on, the text is that of join_transcript, except that numbers never touch.
    """
    _check_options(locale, max_continuous_gap_ms)
    if isinstance(segments, (str, Mapping)):
        raise TypeError("Expected a list of segments")
    items = [_segment(raw) for raw in segments]
    return _Layout(items, _Context(), locale, max_continuous_gap_ms).render(0, len(items), 0)


# Offsets


def _check_range(text: str, start: object, end: object) -> None:
    if type(start) is not int or type(end) is not int or not 0 <= start <= end <= len(text):
        raise ValueError("Expected a range inside the text")


def _mapping(display: TranscriptDisplay, raw: DisplayRange, shown: DisplayRange, low: int, high: int) -> DisplayMapping:
    spans = [span for span in display.spans[low : high + 1] if span.raw.start < span.raw.end]
    return DisplayMapping(
        raw, shown, tuple(span.index for span in spans), tuple(span.source_segment_id for span in spans)
    )


def map_raw_to_display(display: TranscriptDisplay, start: int, end: int) -> DisplayMapping:
    """Where raw_text[start:end] stands in display_text. The separators inside are covered."""
    _check_range(display.raw_text, start, end)
    spans = display.spans

    def holds(position: int) -> int:
        return bisect_right(spans, position, key=lambda span: span.raw.start) - 1

    if start == end:
        at = len(display.display_text)
        if start < len(display.raw_text):
            span = spans[holds(start)]
            at = span.display.start + start - span.raw.start
        return DisplayMapping(DisplayRange(start, end), DisplayRange(at, at), (), ())
    low, high = holds(start), holds(end - 1)
    first, last = spans[low], spans[high]
    shown = DisplayRange(first.display.start + start - first.raw.start, last.display.start + end - last.raw.start)
    return _mapping(display, DisplayRange(start, end), shown, low, high)


def map_display_to_raw(display: TranscriptDisplay, start: int, end: int) -> DisplayMapping:
    """Which raw text display_text[start:end] shows. Separators at its ends are left out of the result."""
    _check_range(display.display_text, start, end)
    spans = display.spans
    low = bisect_right(spans, start, key=lambda span: span.display.end)  # The first that ends after start.
    if low == len(spans):
        size = len(display.raw_text)
        return DisplayMapping(DisplayRange(size, size), DisplayRange(start, end), (), ())
    first = spans[low]
    begin = max(start, first.display.start)
    if start == end or begin >= end:  # Empty, or a separator only.
        at = first.raw.start + begin - first.display.start
        return DisplayMapping(DisplayRange(at, at), DisplayRange(start, end), (), ())
    high = bisect_left(spans, end, key=lambda span: span.display.start) - 1  # The last that starts before end.
    while spans[high].raw.start == spans[high].raw.end:
        high -= 1
    last = spans[high]
    stop = min(end, last.display.end)
    raw = DisplayRange(first.raw.start + begin - first.display.start, last.raw.start + stop - last.display.start)
    return _mapping(display, raw, DisplayRange(begin, stop), low, high)


def to_code_point_offset(text: str, utf16_offset: int) -> int:
    """An offset of JavaScript, such as one from a browser, as a position in `text`. Inside a pair: its start."""
    if type(utf16_offset) is int and utf16_offset >= 0:
        units = 0
        for i, char in enumerate(text):
            units += 2 if char > "\uffff" else 1
            if units > utf16_offset:
                return i
        if units == utf16_offset:
            return len(text)
    raise ValueError("Expected an offset inside the text")


def to_utf16_offset(text: str, code_point_offset: int) -> int:
    if type(code_point_offset) is not int or not 0 <= code_point_offset <= len(text):
        raise ValueError("Expected an offset inside the text")
    return code_point_offset + sum(char > "\uffff" for char in text[:code_point_offset])


# Session


def _moved(chunks: Sequence[SettledDisplay]) -> SettledDisplay:
    """Neighboring chunks as one."""
    if len(chunks) == 1:
        return chunks[0]
    head = chunks[0]
    spans: list[DisplaySpan] = []
    ambiguities: list[DisplayAmbiguity] = []
    for chunk in chunks:
        if chunk is head:
            spans += chunk.spans
            ambiguities += chunk.ambiguities
            continue
        raw, shown = chunk.raw_offset - head.raw_offset, chunk.display_offset - head.display_offset
        first = chunk.first_index - head.first_index

        def by(offset: int, where: DisplayRange) -> DisplayRange:
            return DisplayRange(where.start + offset, where.end + offset)

        spans += (
            replace(span, index=span.index + first, raw=by(raw, span.raw), display=by(shown, span.display))
            for span in chunk.spans
        )
        ambiguities += (
            replace(
                item, raw_range=by(raw, item.raw_range), display_range=by(shown, item.display_range),
                source_indexes=tuple(i + first for i in item.source_indexes),
            )
            for item in chunk.ambiguities
        )  # fmt: skip
    return SettledDisplay(
        "".join(chunk.raw_text for chunk in chunks), "".join(chunk.display_text for chunk in chunks),
        tuple(spans), tuple(ambiguities), _status(spans), head.raw_offset, head.display_offset, head.first_index,
    )  # fmt: skip


@dataclass(frozen=True)
class _Open:
    segment: _Segment
    revision: int
    final: bool


_ACCEPTED = TranscriptDisplayPushResult("accepted")


def _ignored(reason: str) -> TranscriptDisplayPushResult:
    return TranscriptDisplayPushResult("ignored", reason=reason)  # type: ignore[arg-type]


class TranscriptDisplaySession:
    """The display of a recording while it runs. Takes the wire events of WireEncoder and those of voice streams.

    Commits never change. push() returns display text that is final, once. What a later number could still
    change waits, with at most 64 commits. After that many without an end the display can differ from
    format_transcript_display: the next border is then taken as unknown.

    With segmentIndex and collect_text=False the memory does not grow with the recording. With segmentId it
    grows by one ID for each commit, because nothing else tells a repeated final. Not thread-safe.
    """

    def __init__(
        self,
        recording_id: str | None = None,
        *,
        locale: DisplayLocale = "preserve",
        max_continuous_gap_ms: float = MAX_CONTINUOUS_GAP_MS,
        max_segments: int = MAX_OPEN_SEGMENTS,
        collect_text: bool = True,
        start_index: int = 0,
    ) -> None:
        _check_options(locale, max_continuous_gap_ms)
        if recording_id is not None and _id(recording_id) is None:
            raise ValueError("Expected recording_id to be a string with text, without half of a surrogate pair")
        if type(max_segments) is not int or not 1 <= max_segments <= _SAFE_INTEGER:
            raise ValueError("Expected max_segments to be an integer of 1 or more")
        if type(start_index) is not int or not 0 <= start_index <= _SAFE_INTEGER:
            raise ValueError("Expected start_index to be an integer of 0 or more")
        if not isinstance(collect_text, bool):
            raise TypeError("Expected collect_text to be True or False")
        self._locale, self._max_gap = locale, max_continuous_gap_ms
        self._max_segments, self._collect = max_segments, collect_text
        self._recording = recording_id
        self._bound = recording_id is not None
        self._status: DisplaySessionStatus = "recording"
        self._key: Literal["index", "id"] | None = None
        self._next = start_index
        self._open: dict[Union[int, str], _Open] = {}
        self._ids: set[str] = set()
        self._end_at: int | None = None  # The end came, but not yet all commits that it counts.
        self._commits = self._gaps = self._dropped = 0
        self._tail: list[_Segment] = []
        self._context = _Context()
        self._raw = self._display = self._settled = 0  # Characters, and commits, before the tail.
        self._kept: list[SettledDisplay] = []

    # Input

    def push(self, raw: object) -> TranscriptDisplayPushResult:
        event = _read(raw) if isinstance(raw, Mapping) else {}
        if self._status not in ("recording", "paused"):
            return _ignored("terminal")
        named = "recordingId" in event
        recording = event.get("recordingId")
        if self._bound and (recording != self._recording or named != (self._recording is not None)):
            return _ignored("recording-mismatch")
        if named and _id(recording) is None:
            return _ignored("invalid")
        result = self._apply(event)
        if not self._bound and result.status == "accepted" and (named or event["type"] not in ("ready", "input")):
            self._recording, self._bound = _id(recording), True
        return result

    def _apply(self, event: dict[str, object]) -> TranscriptDisplayPushResult:
        kind = event.get("type")
        if kind == "transcript" or kind == "gap":
            return self._transcript(event, kind == "gap")
        if kind == "input" or kind == "ready":
            return _ACCEPTED
        if kind == "resume" or (kind == "error" and event.get("recoverable") is True):
            self._drop()
            self._status = "recording" if kind == "resume" else "paused"
            return _ACCEPTED
        if kind == "error":
            return self._accepted(self._finish("failed"))
        return self._end(event) if kind == "end" else _ignored("invalid")

    def _end(self, event: dict[str, object]) -> TranscriptDisplayPushResult:
        state = event.get("state", "completed")
        if state == "cancelled" or state == "failed":
            return self._accepted(self._finish(state))
        if state != "completed":
            return _ignored("invalid")
        if self._status == "paused":
            return _ignored("paused")
        if self._end_at is not None:
            return _ignored("stale-or-duplicate")
        count = _offset(event["segments"]) if "segments" in event else 0
        if count is None:  # As absent, it would end the recording early.
            return _ignored("invalid")
        if self._key != "id" and count > self._next:
            self._end_at, self._key = count, "index"  # With IDs, the count would never be reached.
            return _ACCEPTED
        return self._accepted(self._finish("completed"))

    def _transcript(self, event: dict[str, object], gap: bool) -> TranscriptDisplayPushResult:
        if self._status == "paused":
            return _ignored("paused")
        indexed = "segmentIndex" in event
        key = _offset(event["segmentIndex"]) if indexed else _id(event.get("segmentId"))
        revision = 0 if gap else _offset(event.get("revision"))
        final = gap or event.get("isFinal")
        if (
            key is None or revision is None or not isinstance(final, bool) or (gap and not indexed)
            or (self._key is not None and self._key != ("index" if indexed else "id"))
        ):  # fmt: skip
            return _ignored("invalid")
        old = self._open.get(key)
        committed = key < self._next if isinstance(key, int) else key in self._ids
        if committed or (old and (old.final or (not gap and revision <= old.revision))):
            return _ignored("stale-or-duplicate")
        ahead = key - self._next if isinstance(key, int) else 0 if old else len(self._open)
        if ahead >= self._max_segments:
            return TranscriptDisplayPushResult("backpressure", segment_index=self._next, max_segments=self._max_segments)
        if gap:
            event.update(text="", kind="gap")
        if not isinstance(event.get("text"), str):
            return _ignored("invalid")
        self._key = "index" if indexed else "id"
        self._open[key] = _Open(_segment(event), revision, final)
        chunks: list[SettledDisplay] = []
        if isinstance(key, str):
            if final:
                self._ids.add(key)
                self._commit(self._open.pop(key), chunks)
        else:
            while (head := self._open.get(self._next)) is not None and head.final:
                self._commit(self._open.pop(self._next), chunks)
                self._next += 1
                if self._next == self._end_at:
                    rest = self._finish("completed")
                    chunks += [rest] if rest else []
        return self._accepted(_moved(chunks) if chunks else None)

    def _accepted(self, settled: SettledDisplay | None) -> TranscriptDisplayPushResult:
        return TranscriptDisplayPushResult("accepted", settled) if settled else _ACCEPTED

    # Commits

    def _commit(self, entry: _Open, chunks: list[SettledDisplay]) -> None:
        self._commits += 1
        self._gaps += entry.segment.kind == "gap"
        self._tail.append(entry.segment)
        layout = self._layout(self._tail)
        count = layout.tail_start()
        limit = len(self._tail) - count >= MAX_TAIL_SEGMENTS
        if limit:
            count = len(self._tail)
        if count:
            chunks.append(self._settle(layout, count))
            self._context.cut |= limit

    def _layout(self, segments: Sequence[_Segment]) -> _Layout:
        return _Layout(segments, self._context, self._locale, self._max_gap)

    def _chunk(self, layout: _Layout, count: int) -> SettledDisplay:
        part = layout.render(0, count, self._settled)
        return SettledDisplay(
            part.raw_text, part.display_text, part.spans, part.ambiguities, part.timestamp_status,
            self._raw, self._display, self._settled,
        )  # fmt: skip

    def _settle(self, layout: _Layout, count: int) -> SettledDisplay:
        chunk = self._chunk(layout, count)
        self._context = layout.context_after(count)
        del self._tail[:count]
        self._raw += len(chunk.raw_text)
        self._display += len(chunk.display_text)
        self._settled += count
        if self._collect:
            self._kept.append(chunk)
        return chunk

    def _drop(self) -> None:
        self._dropped += len(self._open)
        self._open.clear()
        self._end_at = None  # An end that waited for them. The producer sends its own again.

    def _finish(self, status: DisplaySessionStatus) -> SettledDisplay | None:
        self._drop()
        self._status = status
        self._ids.clear()
        return self._settle(self._layout(self._tail), len(self._tail)) if self._tail else None

    # Output

    def state(self) -> TranscriptDisplayState:
        layout = self._layout(self._tail)
        committed = self._chunk(layout, len(self._tail))
        if self._kept:
            self._kept = [_moved(self._kept)]
            committed = _moved([*self._kept, committed]) if self._tail else self._kept[0]
        return TranscriptDisplayState(
            self._recording, self._status, committed, self._partial(layout), self._commits, self._gaps, self._dropped
        )

    def _partial(self, committed: _Layout) -> TranscriptDisplay | None:
        """Open entries after the tail. They may not move a space that is already on the screen."""
        if not self._open:
            return None
        keys = sorted(self._open) if self._key == "index" else self._open  # type: ignore[type-var]
        size = len(self._tail)
        layout = self._layout([*self._tail, *(self._open[key].segment for key in keys)])
        separators, border = list(layout.separators), len(committed.raw)
        for run in layout.runs:
            if border in run.crossings and any(
                committed.separators[committed.segment_at(b)] for b in run.crossings if b < border
            ):
                separators[layout.segment_at(border)] = " "
        return layout.render(size, len(layout.segments), self._settled + size, separators)

    def cancel(self, *, discard_committed: bool = False) -> SettledDisplay | None:
        """Ends the session and returns the display that was still open to change."""
        return self._stop("cancelled", discard_committed is True)

    def revoke(self, *, discard_committed: bool = False) -> SettledDisplay | None:
        """As cancel(), for a host that lost the permission."""
        return self._stop("revoked", discard_committed is True)

    def _stop(self, status: DisplaySessionStatus, discard: bool) -> SettledDisplay | None:
        if self._status not in ("recording", "paused"):
            return None
        rest = self._finish(status)
        if not discard:
            return rest
        self._kept.clear()
        self._context = _Context()
        self._raw = self._display = self._settled = 0
        return None



def join_punctuation(parts: Iterable[str]) -> str:
    """Join parts of one continuous stretch of speech, deciding only the space at each border."""
    if isinstance(parts, (str, Mapping)):
        raise TypeError("Expected a list of parts")
    pieces: list[str] = []
    tail = ""
    for raw in parts:
        if not isinstance(raw, str):
            raise TypeError("Expected transcript text")
        part = _well_formed(raw)
        if not part:
            continue
        if not tail:
            pieces.append(part)
            tail = part[-2:]
            continue
        prev, first = tail[-1], part[0]
        left, right = tail.translate(_FOLD), part[:2].translate(_FOLD)
        starts_num = bool(_SIGNED_DIGIT.match(right))
        join = (
            prev in _SPACE
            or first in _SPACE
            or (len(left) == 2 and left[0] in _DIGITS and left[1] in ".:" and right[0] in _DIGITS)
            or (
                left[-1] in _DIGITS
                and (
                    (len(right) == 2 and right[0] in ".:" and right[1] in _DIGITS)
                    or right[0] in "%‰"
                )
            )
            or (
                not (starts_num and left[-1] == "%")
                and (
                    (first in _CLOSING and part[1:2].translate(_FOLD) not in _ALNUM)
                    or prev in _OPENING
                    or prev in _WIDE_NO_PCT
                    or first in _WIDE_OPENING
                    or (is_cjk(prev) and is_cjk(first) and not starts_num)
                )
            )
        )
        if not join:
            pieces.append(" ")
        pieces.append(part)
        tail = (tail + part)[-2:]
    return "".join(pieces)

__all__ = [
    "DisplayAmbiguity",
    "DisplayMapping",
    "DisplayRange",
    "DisplaySegment",
    "DisplaySpan",
    "DisplayTimeRange",
    "SettledDisplay",
    "TranscriptDisplay",
    "TranscriptDisplayPushResult",
    "TranscriptDisplaySession",
    "TranscriptDisplayState",
    "format_transcript_display",
    "join_punctuation",
    "map_display_to_raw",
    "map_raw_to_display",
    "to_code_point_offset",
    "to_utf16_offset",
]
