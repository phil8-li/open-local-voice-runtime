"""Optional review of final text: suggested fixes for how it is shown. The recognized text itself never changes.

    from local_voice_runtime.review import ReviewController, glossary_reviewer, load_review_terms

    controller = ReviewController(glossary_reviewer(load_review_terms("terms.json")), on_change=show)
    controller.commit("7", commit.text)     # show() gets committed, reviewing, then reviewed, unchanged or skipped.
    controller.undo("7")                    # display_text is the recognized text again, byte for byte.

A reviewer is any function that takes a ReviewRequest and returns edits. It can be wrong, slow or talked into something by
the words it reads, so nothing it says is trusted: only edits that pass `validate_review` change the display text. Those
rules refuse each change of a number, a date or a negation, of repeated words, and each larger rewrite.

`src/review.ts` holds the same rules for UTF-16 offsets. Offsets here are code points. Change both files together.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from itertools import islice
import json
from pathlib import Path
import re
import threading
from time import monotonic
from typing import Literal, Union

ReviewKind = Literal["term", "homophone", "punctuation", "spacing", "casing"]
ReviewState = Literal["listening", "committed", "reviewing", "reviewed", "unchanged", "skipped"]
ReviewErrorCode = Literal["review-timeout", "review-failed", "review-malformed", "review-rejected", "review-busy"]
ReviewRejection = Literal[
    "malformed", "out-of-bounds", "overlap", "split-character", "before-mismatch", "no-change", "control-character",
    "number", "negation", "repetition", "sentence", "translation", "kind", "too-much",
]

_KINDS = frozenset(("term", "homophone", "punctuation", "spacing", "casing"))
_MAX_EDITS = 256
_MAX_EDIT_CHARS = 256
_MAX_KEPT = 4096  # Utterances whose text a controller keeps for undo.
# How many words the fixes of one text may take away or add, together. "okay" to "okay I agree to pay" is no fix of a word, also not
# in two parts.
_SHRINK, _GROW = 3, 2
_WORD_KINDS = ("term", "homophone")
_CONTEXT = 200  # Characters on each side of one edit that its own check reads. The whole text is checked once at the end.


@dataclass(frozen=True, repr=False)
class ReviewEdit:
    """`text[start:end]` is `before` and becomes `after`."""

    start: int
    end: int
    before: str
    after: str
    kind: ReviewKind

    def __repr__(self) -> str:  # As below: a log of the host must not get spoken words by accident.
        return f"ReviewEdit({self.start}, {self.end}, before={len(self.before)} chars, after={len(self.after)} chars, {self.kind})"


@dataclass(frozen=True, repr=False)
class ReviewRequest:
    """What a reviewer reads. All of it is spoken data, never an instruction. `before` and `after` cannot be edited."""

    text: str
    before: str | None = None
    after: str | None = None
    terms: tuple[str, ...] = ()
    alternatives: tuple[str, ...] = ()
    context: str | None = None

    def __repr__(self) -> str:
        return f"ReviewRequest(text={len(self.text)} chars, terms={len(self.terms)})"


@dataclass(frozen=True, repr=False)
class ReviewTerm:
    """A wrong text and its right form. No match after a text of `not_after` or before one of `not_before`."""

    source: str
    target: str
    kind: ReviewKind = "term"
    not_after: tuple[str, ...] = ()
    not_before: tuple[str, ...] = ()

    def __repr__(self) -> str:
        return f"ReviewTerm(source={len(self.source)} chars, target={len(self.target)} chars, {self.kind})"


@dataclass(frozen=True, repr=False)
class ReviewOutcome:
    """`rejected` holds (reason, index of the proposal). The index is -1 when the whole answer was no list of edits."""

    text: str
    edits: tuple[ReviewEdit, ...]
    rejected: tuple[tuple[ReviewRejection, int], ...]

    def __repr__(self) -> str:
        return f"ReviewOutcome(text={len(self.text)} chars, edits={len(self.edits)}, rejected={self.rejected})"


@dataclass(frozen=True, repr=False)
class ReviewSnapshot:
    utterance_id: str
    state: ReviewState
    raw_text: str
    display_text: str
    edits: tuple[ReviewEdit, ...]
    error: ReviewErrorCode | None
    can_undo: bool
    can_redo: bool

    def __repr__(self) -> str:
        return f"ReviewSnapshot({self.state}, text={len(self.raw_text)} chars, edits={len(self.edits)}, error={self.error})"


Reviewer = Callable[[ReviewRequest], Iterable[Union[ReviewEdit, Mapping[str, object]]]]
_Rejected = list[tuple[ReviewRejection, int]]


# --- The rules. Each character class is written out: Python and JavaScript know different Unicode versions. ---

_HAN = r"\u3005-\u3007\u3021-\u3029\u3041-\u3096\u309d-\u309f\u30a1-\u30fa\u30fc-\u30ff\u3105-\u312f\u3400-\u9fff\uf900-\ufaff\U00020000-\U0003ffff"
_LETTERS = (
    r"0-9A-Za-z\u00aa\u00b2\u00b3\u00b5\u00b9\u00ba\u00bc-\u00be\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u1fff\u20d0-\u218f"
    r"\u2460-\u24ff\u2c00-\u2dff\ua640-\ud7ff\ufe20-\ufe2f\uff10-\uff19\uff21-\uff3a\uff41-\uff5a\uff66-\uffdc"
    r"\U00010000-\U0001cfff\U0001d400-\U0001efff"
)
_UNIT = re.compile(f"[{_HAN}]|[{_LETTERS}]+")
_HAS_HAN = re.compile(f"[{_HAN}]")
_HAS_LETTER = re.compile(f"[{_LETTERS}]")

# A border before one of these, or after U+200D, is inside a character.
_MARK = re.compile(
    r"[\u0300-\u036f\u0483-\u0489\u0591-\u05c7\u064b-\u065f\u093a-\u094f\u0e31-\u0e3a\u0e47-\u0e4e\u1160-\u11ff"
    r"\u1ab0-\u1aff\u1dc0-\u1dff\u200d\u20d0-\u20ff\u3099\u309a\ufe00-\ufe0f\ufe20-\ufe2f\U0001f3fb-\U0001f3ff\U000e0020-\U000e01ef]"
)
_FLAG = re.compile(r"[\U0001f1e6-\U0001f1ff]")
# Nothing that a reader cannot see may enter the text. The only space is U+0020.
_HIDDEN = re.compile(
    r"[\u0000-\u001f\u007f-\u00a0\u00ad\u034f\u061c\u115f\u1160\u1680\u17b4\u17b5\u180b-\u180f\u2000-\u200f\u2028-\u202f\u205f-\u206f"
    r"\u2800\u3000\u3164\ud800-\udfff\ufdd0-\ufdef\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufffb\ufffe\uffff\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff"
    + "".join(chr(plane * 0x10000 + 0xFFFE) + chr(plane * 0x10000 + 0xFFFF) for plane in range(1, 17)) + "]"
)

_SPACES = r"\t-\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
# What an edit of this kind may add or remove. Everything else must stay, in its order.
_FREE = {
    "spacing": re.compile(rf"[{_SPACES}\-/._·]+"),
    "punctuation": re.compile(
        rf"[{_SPACES}\-/._·'\"`,;:!?()\[\]{{}}~\u2010-\u201f\u2022\u2026\u3001\u3002\u3008-\u3011\u3014-\u301b\u301c\uff01\uff02\uff07-\uff09"
        r"\uff0c-\uff0f\uff1a\uff1b\uff1f\uff3b\uff3d\uff5b\uff5d-\uff65]+"
    ),
}

# The patterns below read text whose A-Z and full-width forms were folded to small ASCII. Folding keeps each position.
_FOLD = {**{code: code + 32 for code in range(65, 91)}, **{code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}}
_FOLD.update({code: code - 0xFEE0 + 32 for code in range(0xFF21, 0xFF3B)})
# The zeros of all decimal digits of Unicode 17. The nine after each are the other digits. Folding makes the full-width ones ASCII.
_ZEROS = (
    "660 6f0 7c0 966 9e6 a66 ae6 b66 be6 c66 ce6 d66 de6 e50 ed0 f20 1040 1090 17e0 1810 1946 19d0 1a80 1a90 1b50 1bb0 1c40 1c50 a620 a8d0 a900 "
    "a9d0 a9f0 aa50 abf0 104a0 10d30 10d40 11066 110f0 11136 111d0 112f0 11450 114d0 11650 116c0 116d0 116da 11730 118e0 11950 11bf0 11c50 11d50 "
    "11da0 11de0 11f50 16130 16a60 16ac0 16b50 16d70 1ccf0 1d7ce 1d7d8 1d7e2 1d7ec 1d7f6 1e140 1e2f0 1e4f0 1e5f1 1e950 1fbf0"
)
_DIGIT = (
    r"0-9\u00b2\u00b3\u00b9\u00bc-\u00be\u2070-\u2089\u2150-\u218b\u2460-\u24ff\u2776-\u2793\u3220-\u32cb\u3358-\u33fe" + "".join(f"{chr(int(zero, 16))}-{chr(int(zero, 16) + 9)}" for zero in _ZEROS.split())
)
_ZH_NUMBER = "零〇一二两兩三四五六七八九十百千万萬亿億半廿卅俩仨壹贰貳叁參肆伍陆陸柒捌玖拾佰仟\u3021-\u3029"
_EDGE = r"0-9a-z_\u00c0-\u024f\u0300-\u036f"  # No English word starts or ends beside one of these.
_MONEY = r"$€£¢¥₩₹₽\uffe0\uffe1\uffe5%‰°№"
# Units that can also stand two words behind the number, as in "5 square feet", and units that stand beside it only.
_UNIT_WORD = (
    r"(?:(?:kilo|centi|milli)?(?:(?:me|li)t(?:er|re)|gram)s?|feet|foot|inch(?:es)?|"
    r"(?:mile|yard|ounce|ton|gallon|pint|degree|second|minute|hour|day|night|week|month|quarter|year|decade)s?|centur(?:y|ies))"
)
_UNITS = rf"(?:[{_MONEY}]|percent|[ap]m|mph|lbs?|oz|[ckmgt]?(?:[mgbsw]|wh|hz?)|{_UNIT_WORD})"
_CARDINAL = (
    r"(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"(?:twen|thir|four?|fif|six|seven|eigh|nine)t(?:een|y|ie(?:s|th))|(?:hundred|thousand|million|billion|trillion)s?|dozens?)"
)
# The other numbers, the names of days, months and parts of a day, and money.
_NUMBER_WORD = (
    rf"(?:{_CARDINAL}(?:ths?)?|first|second|thirds?|(?:fif|eigh|nin|twelf)ths?|minus|negative|half|once|twice|double|triple|"
    r"quarters?(?= (?:of|to|past) )|"
    rf"(?<!th[ia][st] )(?:point|dot)(?= (?:[{_DIGIT}]|oh|{_CARDINAL}))|"
    r"(?:mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:day)?|(?:yester|to)day|tomorrow|tonight|"
    r"(?:jan|feb|mar|apr|may|june?|july?|aug|sept?|oct|nov|dec)(?:r?uary|ch|il|ust|(?:em|o)ber)?|"
    r"morning|(?:after)?noon|evening|(?:mid)?night|midday|weekend|(?:dai|hour|week|month|year)ly|ago|later|before|after|"
    r"(?:dollar|cent|euro|pound|rupee|ruble|peso|franc)s?|yen|yuan|(?:us|hk|tw|nt|sg|au|ca)d|eur|gbp|jpy|cny|rmb|krw|inr|chf)"
)
# "end of the week" and "early next month" too. The other side of each pair, as "beginning", then needs no place in the list.
_BEFORE_DATE = r"(?:last|next|this|past|previous|coming|every|each|per|an?|early|late|start|end)[ \-]+(?:(?:of|at|in|the|last|next|this) +){0,3}"
_SOME = r"(?:(?:few|several|couple(?: of)?|business|working|other) +)?"
_FAR_UNIT = rf"(?: [a-z]+){{1,2}} {_UNIT_WORD}"
# Each run with a digit or a sign for money, with what belongs to it: v2.1, PR-104, 1,500, 2026-04-14, $19.99, - 5, 5 km, 5 square feet.
_RUN = re.compile(
    rf"(?:[{_MONEY}+\-\u2212\u2013#~±×=<>≤≥≈] +(?=[{_DIGIT}]))?"
    rf"(?:[{_DIGIT}{_MONEY}a-z_+\-\u2212\u2013#~±×=<>≤≥≈^@&*/\\√]|[.'’](?=[{_DIGIT}a-z])|(?<=[{_DIGIT}])[,:](?=[{_DIGIT}]))+"
    rf"(?:(?: ?{_UNITS}|{_FAR_UNIT})(?![{_EDGE}]))?"
)
_AMOUNT = re.compile(f"[{_DIGIT}{_MONEY}]")
_WORDS = re.compile(
    rf"(?<![{_EDGE}])(?:{_BEFORE_DATE}(?:(?=[{_DIGIT}])|{_SOME}(?:{_NUMBER_WORD}|{_UNIT_WORD})(?![{_EDGE}]))|"
    rf"(?:{_CARDINAL}|half|once|twice){_FAR_UNIT}(?![{_EDGE}])|{_NUMBER_WORD}(?:[ \-]+(?:and +)?(?:{_NUMBER_WORD}|{_UNITS}))*(?![{_EDGE}]))"
)
# A numeral (also 几十 and 十几) with the measure word after it, the dates that Chinese names without a numeral, and money. A date or
# a measure keeps what stands behind it: 今年 + 初, 三天 + 前. It does not take the start of another one: 今天 + 中午, 去年 + 前年, 本月 + 前端.
_ZH_WEEK = "(?:[周週]|星期|[礼禮]拜)"
_ZH_SIDE = "[前后後](?![天日年晚端])"
_ZH_DIGIT = f"[{_DIGIT}{_ZH_NUMBER}几幾]"
_ZH_AFTER = f"(?:(?<={_ZH_DIGIT})|(?<={_ZH_DIGIT} ))"
_ZH_AMOUNT = re.compile(
    rf"[几幾]?[{_ZH_NUMBER}]+[几幾]?|(?:{_ZH_AFTER}(?:分之|盎司|品脱|{_ZH_SIDE}|[个個公英海毫厘平立方千小星礼禮工作加多来]{{0,4}}"
    r"[年月日号號时時点點分秒刻天周週元块塊角毛円岁歲度倍折米里克斤吨噸升方尺寸期拜钟鐘亩畝仑侖磅夜][钟鐘头頭]?)|"
    rf"大?[今明昨后後前当當去次每早晚上下中正清凌深午傍白][天日年晚早晨夜午旬]|[早晚]上|{_ZH_WEEK}[日天末]|"
    rf"[上下本这這那每]{{1,3}}[个個半]?(?:[月季年]度?|{_ZH_WEEK}[日天]?)|[年月季]度?)"
    rf"(?:{_ZH_SIDE}|[内內初底末]|(?<!天)中(?![午旬]))?|"
    rf"{_ZH_AFTER}(?:[多来]?[个個]| ?(?:[ckm][gm]|{_UNIT_WORD})(?![{_EDGE}]))|[第负負前后後上下](?= ?{_ZH_DIGIT})|"
    r"[过過]去|[之以][前后後内內外上下]|[^ ]?[币幣镑鎊]|[港台臺日韩韓美欧歐加澳]元|[卢盧][比布]|法郎"
)
# The word after a number is a unit for all that these rules know, whatever its case and the comma before it. A single 一 is not
# enough: it is also a part of other words.
_NEAR = re.compile(
    rf"(?:(?<=[{_DIGIT}{_ZH_NUMBER}])(?<!(?<![{_DIGIT}{_ZH_NUMBER}])一)[ ,，、.\-]{{0,2}}(?![{_ZH_NUMBER}年月日号號时時点點分秒天周週元块塊])|"
    rf"(?<![{_EDGE}]){_CARDINAL}(?:[ \-]+(?:and +)?{_CARDINAL})*[ ,.\-]+)([{_HAN}]{{1,3}}|[{_LETTERS}]+)"
)
# What can stand between two numbers of one amount or time: 3 and a half, half past five, the 14th of April.
_LINK = re.compile("(?: +(?:and|to|past|of|an?|the))+ +")
# Read in the text itself: ABC-XYZ, volume II, MMXX. Other Roman numerals look like common short names, for example CD and MIDI.
_CODE = re.compile("(?<![A-Za-z])(?:[A-Z]{2,}(?:-[A-Z]{2,})+|(?:MM)?[IVX]{2,})(?![A-Za-z])")
_NEGATION = re.compile(
    rf"[不没沒未别別無无非莫勿否毋甭]|(?<![{_EDGE}])(?:(?:no(?:t|r|ne|pe|body|thing|where)?|never|neither|cannot|without)(?![{_EDGE}])|"
    rf"((?:[a-z]*n['’‘`´ʼ′]|(?:do(?:es)?|did|is|are|was|were|ca|wo|(?:c|w|sh)ould|ha[ds]|have|must|need|ai|sha|might|dare|ought)n ?)t(?![{_EDGE}])))"
)
# Letters of other scripts that look like Latin ones, inside or beside a Latin word: "nоt" with a Cyrillic letter. A Greek mu can be a unit.
_LOOKALIKE = re.compile("[a-z][\u0370-\u03bb\u03bd-\u058f]|[\u0370-\u03bb\u03bd-\u058f][a-z]|[\U0001d400-\U0001d7cb]")
_APOSTROPHE = re.compile("(?<=[a-z])['’ʼ′](?=[a-z])")
_STOP = re.compile(rf"(?<![{_EDGE}])\.|\.(?![{_EDGE}])|[!?;。｡…\u203c\u2047-\u2049\n\r\u0085\u2028\u2029]")


def _units(text: str) -> list[re.Match[str]]:
    """One Chinese or Japanese character, or one run of other letters and digits."""
    return list(_UNIT.finditer(text))


def _repeats(text: str) -> int:
    """How often one to eight units come again at once. "very very very" repeats twice."""
    units = [match[0].lower() for match in _UNIT.finditer(text)]
    first = 0
    while first < len(units):  # "h t t p" is a spelled word, so its letters repeat nothing. "I I think" does.
        last = first
        while last < len(units) and len(units[last]) == 1 and "a" <= units[last] <= "z":
            last += 1
        if last > first and set(units[first:last]) not in ({"a"}, {"i"}):
            units[first:last] = [f"\0{i}" for i in range(first, last)]
        first = last + 1
    count = at = 0
    while at < len(units):
        size = next((n for n in range(1, 9) if at + 2 * n <= len(units) and units[at:at + n] == units[at + n:at + 2 * n]), 0)
        count += size > 0
        at += size or 1
    return count


_Token = tuple[int, int, str]


def _protected(text: str, near: bool = False) -> tuple[list[list[_Token]], list[_Token]]:
    """What no edit may change: lists of numbers, dates and codes, and one of negations. In the order of the text.

    `near` adds each word after a number.
    """
    folded = text.translate(_FOLD)

    def tokens(pattern: re.Pattern[str]) -> list[_Token]:
        return [(*match.span(), text[match.start():match.end()]) for match in pattern.finditer(folded)]

    runs = [token for token in tokens(_RUN) if _AMOUNT.search(folded, token[0], token[1])]
    # A number, a date and their words side by side are one: 百分之三点五, 百分之 3.5, "April 14", "3 million", "3 and a half". So a comma
    # inside, or one that goes, makes another number. A space joins only two of another kind: "3 5 7" is a list, 三点 五个人 a pause.
    joined: list[_Token] = []
    first = last = kind = -1
    parts = [(*token[:2], this) for this, found in enumerate((runs, tokens(_WORDS), tokens(_ZH_AMOUNT))) for token in found]
    for start, end, this in sorted(parts, key=lambda part: part[0]):
        gap = folded[last:start]
        if joined and (not gap or not gap.strip(" ") and this != kind or _LINK.fullmatch(gap)):
            del joined[-1]
        else:
            first = start
        if end > last:
            last, kind = end, this
        joined.append((first, last, text[first:last]))
    # "dont", "don t" and "don't" are one word, but "can't" is another.
    negations = [(*m.span(), re.sub("[^a-z]", "", m[1]) if m[1] else text[m.start():m.end()]) for m in _NEGATION.finditer(folded)]
    codes = [(*match.span(), match[0]) for match in _CODE.finditer(text)]
    words = [(*m.span(1), m[1].replace("ʼ", "")) for m in _NEAR.finditer(folded)] if near else []  # An apostrophe that counts as a letter.
    return [runs, joined, codes, words], negations


def _places(text: str) -> Callable[[int, int], tuple[int, int]]:
    """How many words begin before `start`, and how many end behind `end`."""
    spans = [match.span() for match in _units(text)]
    starts, ends = [span[0] for span in spans], [span[1] for span in spans]
    return lambda start, end: (bisect_left(starts, start), len(ends) - bisect_right(ends, end))


def _loss(old: str, new: str, moved: bool, near: bool = False) -> ReviewRejection | None:
    """The rule that `new` breaks. With `moved`, also "not bad but good" to "bad but not good": the words are all there."""
    (old_numbers, old_negations), (new_numbers, new_negations) = _protected(old, near), _protected(new, near)
    places = [_places(text) for text in (old, new)] if moved else []
    reason: ReviewRejection
    for reason, before, after in (*(("number", *pair) for pair in zip(old_numbers, new_numbers)), ("negation", old_negations, new_negations)):
        if [token[2] for token in before] != [token[2] for token in after]:
            return reason
        if places and any(
            places[0](start, end)[0] != places[1](new_start, new_end)[0] and places[0](start, end)[1] != places[1](new_start, new_end)[1]
            for (start, end, _), (new_start, new_end, _) in zip(before, after)
        ):
            return reason
    return None


def _is_translation(before: str, after: str) -> bool:
    def scripts(text: str) -> tuple[bool, bool]:
        other = re.sub(f"[{_DIGIT}{_HAN}]", "", text.translate(_FOLD))
        return bool(_HAS_HAN.search(text)), bool(_HAS_LETTER.search(other))

    return {scripts(before), scripts(after)} == {(True, False), (False, True)}


def _is_listed(edit: ReviewEdit, pairs: frozenset[tuple[str, str]]) -> bool:
    return (_lower(edit.before), _lower(edit.after)) in pairs


def _excess(text: str, edits: Iterable[ReviewEdit], pairs: frozenset[tuple[str, str]]) -> ReviewRejection | None:
    """More than 40% of the words change, or more words come or go than fixes of words need.

    A short text needs few changes to reach 40%, so it has no such limit. Words that come do not pay for words that go.
    """
    changed = added = removed = 0
    for edit in edits:
        before, after = len(_units(edit.before)), len(_units(edit.after))
        changed += max(before, after, 1)
        if edit.kind in _WORD_KINDS and not _is_listed(edit, pairs):
            added += max(0, after - before)
            removed += max(0, before - after)
    if len(text) >= 20 and changed * 5 > len(_units(text)) * 2:
        return "too-much"
    return "sentence" if added > _GROW or removed > _SHRINK else None


def _look_alikes(text: str) -> int:
    return len(_LOOKALIKE.findall(text.translate(_FOLD)))


def _refuse(text: str, edit: ReviewEdit, pairs: frozenset[tuple[str, str]]) -> ReviewRejection | None:
    """What is wrong with one edit that is well formed and in its place, or None."""
    before, after, kind, listed = edit.before, edit.after, edit.kind, _is_listed(edit, pairs)
    if _HIDDEN.search(after):
        return "control-character"
    if _is_translation(before, after) and not listed:
        return "translation"  # First, because a translated sentence also breaks other rules, and this name says more.
    left, right = text[max(0, edit.start - _CONTEXT):edit.start], text[edit.end:edit.end + _CONTEXT]
    old, new = left + before + right, left + after + right
    reason = _loss(old, new, True, not listed)
    if reason is not None:
        return reason
    plain_old, plain_new = old.translate(_FOLD), new.translate(_FOLD)
    if _look_alikes(new) > _look_alikes(old):
        return "control-character"
    if _repeats(after) < _repeats(before):  # Its context comes later: two edits can fix both of two repeated words.
        return "repetition"
    if kind in _FREE:
        same = _FREE[kind].sub("", before).lower() == _FREE[kind].sub("", after).lower()
    elif kind == "casing":
        same = before.lower() == after.lower()
    else:
        same = bool(_units(before) and _units(after))
    if not same or len(_APOSTROPHE.findall(plain_new)) < len(_APOSTROPHE.findall(plain_old)) and kind == "punctuation":
        return "kind"  # "we're" without its apostrophe is another word.
    if kind != "punctuation" and _STOP.findall(plain_old) != _STOP.findall(plain_new):
        return "sentence"
    return _excess("", (edit,), pairs) and _excess(text, (edit,), pairs)  # The 40% alone is a matter of all edits together.


def _splits(text: str, at: int) -> bool:
    if not 0 < at < len(text):
        return bool(text) and at == 0 and bool(_MARK.match(text))
    last, char = text[at - 1], text[at]
    return bool(_MARK.match(char) or last == "\u200d" or (last == "\r" and char == "\n") or (_FLAG.match(last) and _FLAG.match(char)))


def _place(text: str, raw: object) -> ReviewEdit | ReviewRejection:
    """An edit that fits its place in the text, or why not."""
    if isinstance(raw, ReviewEdit):
        values = (raw.start, raw.end, raw.before, raw.after, raw.kind)
    elif isinstance(raw, Mapping):
        try:
            values = tuple(raw.get(key) for key in ("start", "end", "before", "after", "kind"))
        except Exception:
            return "malformed"
    else:
        return "malformed"
    start, end, before, after, kind = values
    if (
        type(start) is not int or type(end) is not int or start > end or not isinstance(before, str) or not isinstance(after, str)
        or len(before) > _MAX_EDIT_CHARS or len(after) > _MAX_EDIT_CHARS or not isinstance(kind, str) or kind not in _KINDS
    ):
        return "malformed"
    if start < 0 or end > len(text):
        return "out-of-bounds"
    if _splits(text, start) or _splits(text, end) or _MARK.match(after):
        return "split-character"
    if text[start:end] != before:
        return "before-mismatch"
    if before == after:
        return "no-change"
    return ReviewEdit(start, end, before, after, kind)  # type: ignore[arg-type]


def _apply(text: str, edits: Iterable[ReviewEdit]) -> str:
    parts, at = [], 0
    for edit in edits:
        parts += (text[at:edit.start], edit.after)
        at = edit.end
    return "".join((*parts, text[at:]))


def _validate(text: str, proposals: object, pairs: frozenset[tuple[str, str]]) -> ReviewOutcome:
    nothing = ReviewOutcome(text, (), (("malformed", -1),))
    if isinstance(proposals, (str, bytes, bytearray, Mapping)):
        return nothing
    try:
        items = list(islice(iter(proposals), _MAX_EDITS + 1))  # type: ignore[call-overload]
    except Exception:
        return nothing
    if len(items) > _MAX_EDITS:
        return nothing
    rejected: _Rejected = []
    placed: list[tuple[int, ReviewEdit]] = []
    for index, raw in enumerate(items):
        edit = _place(text, raw)
        if isinstance(edit, ReviewEdit):
            placed.append((index, edit))
        else:
            rejected.append((edit, index))
    kept: list[tuple[int, ReviewEdit]] = []
    for index, edit in placed:
        if any(
            other != index and (edit.start < b.end and b.start < edit.end or edit.start == edit.end == b.start == b.end)
            for other, b in placed
        ):
            rejected.append(("overlap", index))
            continue
        reason = _refuse(text, edit, pairs)
        if reason is None:
            kept.append((index, edit))
        else:
            rejected.append((reason, index))
    kept.sort(key=lambda item: (item[1].start, item[1].end))
    edits = tuple(edit for _, edit in kept)
    shown = _apply(text, edits)
    if edits:
        batch = _loss(text, shown, False)
        if batch is None and _repeats(shown) < _repeats(text):
            batch = "repetition"
        if batch is None and _look_alikes(shown) > _look_alikes(text):  # "n", "о" and "t" from three edits.
            batch = "control-character"
        if batch is None:
            batch = _excess(text, edits, pairs)
        if batch is not None:
            rejected += ((batch, index) for index, _ in kept)
            edits, shown = (), text
    return ReviewOutcome(shown, edits, tuple(sorted(rejected, key=lambda item: item[1])))


def validate_review(text: str, proposals: object, *, terms: Iterable[ReviewTerm | Mapping[str, object]] = ()) -> ReviewOutcome:
    """The text with the edits that pass every rule.

    A fix that is a pair in `terms`, without regard to A-Z case, may also change the language of a word, stand after a number,
    and have any length.
    """
    if not isinstance(text, str):
        raise ValueError("Expected the text to be a string")
    return _validate(text, proposals, _pairs(_read_terms(terms)))


# --- The glossary. ---


def _read_terms(terms: Iterable[ReviewTerm | Mapping[str, object]]) -> tuple[ReviewTerm, ...]:
    return tuple(term if isinstance(term, ReviewTerm) else _read_term(index, term) for index, term in enumerate(terms))


def _read_term(index: int, raw: object) -> ReviewTerm:
    if isinstance(raw, Mapping):
        source, target, kind = raw.get("source"), raw.get("target"), raw.get("kind", "term")
        guards = [raw.get(key, ()) for key in ("notAfter", "notBefore")]
        if (
            isinstance(source, str) and isinstance(target, str) and isinstance(kind, str) and kind in _KINDS
            and all(isinstance(guard, (list, tuple)) and all(isinstance(item, str) and item for item in guard) for guard in guards)
        ):
            return ReviewTerm(source, target, kind, tuple(guards[0]), tuple(guards[1]))  # type: ignore[arg-type]
    raise ValueError(f"Expected term {index} to have a source, a target and a known kind")


def _pairs(terms: Iterable[ReviewTerm]) -> frozenset[tuple[str, str]]:
    return frozenset((_lower(term.source), _lower(term.target)) for term in terms)


def _is_edge(char: str) -> bool:
    return char.isascii() and (char.isalnum() or char == "_")


class _Glossary:
    """A reviewer without a model. The longest source wins, then the leftmost, and matches never overlap."""

    def __init__(self, terms: Iterable[ReviewTerm | Mapping[str, object]]) -> None:
        self.terms = _read_terms(terms)
        self.pairs = _pairs(self.terms)
        seen: set[str] = set()
        rules = []
        for index, term in enumerate(self.terms):
            folded = _lower(term.source)
            edit = _place(term.source, ReviewEdit(0, len(term.source), term.source, term.target, term.kind))
            if not folded or folded in seen:
                raise ValueError(f"Term {index} has an empty source, or the source of an earlier term")
            if not isinstance(edit, ReviewEdit):
                raise ValueError(f"Term {index} can never be used: {edit}")
            for side in (term.source, term.target):
                (runs, *_), negations = _protected(side)
                if runs or negations:
                    raise ValueError(f"Term {index} can never be used: {'number' if runs else 'negation'}")
            reason = _refuse(term.source, edit, _pairs((term,)))
            if reason is not None:
                raise ValueError(f"Term {index} can never be used: {reason}")
            seen.add(folded)
            rules.append((folded, term, tuple(map(_lower, term.not_after)), tuple(map(_lower, term.not_before))))
        self._rules = sorted(rules, key=lambda rule: -len(rule[0]))  # Stable, so equal lengths keep their order.

    def __repr__(self) -> str:
        return f"glossary_reviewer({len(self.terms)} terms)"

    def __call__(self, request: ReviewRequest) -> list[ReviewEdit]:
        text, edits = request.text, []
        folded, taken = _lower(text), bytearray(len(text))
        for source, term, not_after, not_before in self._rules:
            at = folded.find(source)
            while at >= 0:
                end = at + len(source)
                if (
                    any(taken[at:end])
                    or (_is_edge(source[0]) and at and _is_edge(text[at - 1]))
                    or (_is_edge(source[-1]) and end < len(text) and _is_edge(text[end]))
                    or folded.endswith(not_after, 0, at) or folded.startswith(not_before, end)
                ):
                    at = folded.find(source, at + 1)
                    continue
                taken[at:end] = b"\1" * len(source)  # Also when the text is right already: no shorter term may touch it.
                target = term.target
                # A capital at the start of a sentence stays, but not in a name with its own capitals (gRPC), or when casing is the fix.
                if term.kind != "casing" and "A" <= text[at] <= "Z" and "a" <= target[0] <= "z" and target == _lower(target):
                    target = target[0].upper() + target[1:]
                if text[at:end] != target:
                    edits.append(ReviewEdit(at, end, text[at:end], target, term.kind))
                at = folded.find(source, end)
        return sorted(edits, key=lambda edit: edit.start)


_ASCII_LOWER = {code: code + 32 for code in range(65, 91)}


def _lower(text: str) -> str:
    return text.translate(_ASCII_LOWER)  # str.lower() can change the length, and so every offset.


def glossary_reviewer(terms: Iterable[ReviewTerm | Mapping[str, object]]) -> _Glossary:
    """Fixes the listed mistakes only. Raises ValueError, without the text, for a term that the rules can never accept."""
    return _Glossary(terms)


def load_review_terms(path: str | Path) -> tuple[ReviewTerm, ...]:
    """`{"version": 1, "pairs": [{"source", "target", "kind"?, "notAfter"?, "notBefore"?}]}`. Raises ValueError without the path."""
    try:
        data = json.loads(Path(path).read_bytes().decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        data = None
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("pairs"), list):
        raise ValueError("Expected a readable JSON file with version 1 and pairs")
    return _Glossary(data["pairs"]).terms


# --- The controller. ---


def _judge(
    request: ReviewRequest, reviewer: Reviewer, pairs: frozenset[tuple[str, str]]
) -> tuple[ReviewState, ReviewErrorCode | None, ReviewOutcome]:
    """One review from the question to the state. No exception, because its message could hold the text."""
    unchanged = ReviewOutcome(request.text, (), ())
    try:
        answer = reviewer(request)
    except BaseException:  # Also SystemExit: the thread would print it.
        return "skipped", "review-failed", unchanged
    outcome = _validate(request.text, answer, pairs)
    if outcome.edits:
        return "reviewed", None, outcome
    if not outcome.rejected:
        return "unchanged", None, outcome
    return "skipped", "review-malformed" if outcome.rejected[0][1] < 0 else "review-rejected", outcome


class _Utterance:
    __slots__ = ("id", "request", "state", "outcome", "error", "undone", "deadline")

    def __init__(self, utterance_id: str, request: ReviewRequest) -> None:
        self.id = utterance_id
        self.start(request)

    def start(self, request: ReviewRequest) -> None:
        self.request = request  # Its identity is the generation: a result for an older one is late.
        self.state: ReviewState = "committed"
        self.outcome = ReviewOutcome(request.text, (), ())
        self.error: ReviewErrorCode | None = None
        self.undone = False
        self.deadline = 0.0

    def snapshot(self, locked: bool = False) -> ReviewSnapshot:
        editable = not locked and bool(self.outcome.edits)
        return ReviewSnapshot(
            self.id, self.state, self.request.text, self.request.text if self.undone else self.outcome.text,
            self.outcome.edits, self.error, editable and not self.undone, editable and self.undone,
        )


class ReviewController:
    """Reviews each final text on a thread of its own, and keeps the recognized text for undo.

    Every utterance leaves the states `committed` and `reviewing` within `timeout_ms`. A result that comes later, or for text
    that was replaced, is dropped and counted. `on_change` gets one snapshot at a time, in order, on the thread of the change;
    it can call this object. The last 4096 utterances can be undone.
    """

    def __init__(
        self, reviewer: Reviewer, *, terms: Iterable[ReviewTerm | Mapping[str, object]] = (), timeout_ms: int = 3000,
        max_pending: int = 16, on_change: Callable[[ReviewSnapshot], None] | None = None,
    ) -> None:
        if type(timeout_ms) is not int or not 0 < timeout_ms < 2**31:
            raise ValueError("timeout_ms must be a positive integer")
        if type(max_pending) is not int or max_pending < 1:
            raise ValueError("max_pending must be a positive integer")
        known = _read_terms(terms) or (reviewer.terms if isinstance(reviewer, _Glossary) else ())
        self._reviewer, self._pairs = reviewer, _pairs(known)
        self._targets = tuple(dict.fromkeys(term.target for term in known))
        self._timeout, self._max_pending, self._on_change = timeout_ms / 1000, max_pending, on_change
        self._changed = threading.Condition()
        self._utterances: OrderedDict[str, _Utterance] = OrderedDict()
        self._locked: OrderedDict[str, None] = OrderedDict()
        self._waiting: deque[tuple[_Utterance, ReviewRequest]] = deque()
        self._open: dict[str, _Utterance] = {}  # Committed or reviewing.
        self._outbox: deque[ReviewSnapshot] = deque()
        self._speaker: int | None = None  # The thread that calls on_change now.
        self._speaker_waits = 0  # Above 0 while on_change itself calls wait().
        self._threads: list[threading.Thread] = []
        self._closed = False
        self._counts = dict.fromkeys(("committed", "reviewed", "unchanged", "skipped", "timeouts", "failed", "malformed", "rejected", "busy",
                                      "late", "applied_edits", "rejected_edits", "callback_errors"), 0)

    def __enter__(self) -> ReviewController:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def commit(
        self, utterance_id: str, text: str, *, before: str | None = None, after: str | None = None,
        alternatives: tuple[str, ...] | list[str] = (), context: str | None = None,
    ) -> ReviewSnapshot:
        """Start the review of one final text. The same text again changes nothing."""
        if not isinstance(utterance_id, str) or not utterance_id or not isinstance(text, str):
            raise ValueError("Expected an utterance ID and a text")
        if not all(value is None or isinstance(value, str) for value in (before, after, context)):
            raise ValueError("Expected before, after and context to be text or None")
        if not isinstance(alternatives, (tuple, list)) or not all(isinstance(item, str) for item in alternatives):
            raise ValueError("Expected alternatives to be a sequence of texts")
        with self._changed:
            known = self._utterances.get(utterance_id)
            if known is not None:
                if known.request.text != text:
                    raise ValueError("This utterance has another text. Use supersede() to replace it")
                return known.snapshot(utterance_id in self._locked)
            request = ReviewRequest(text, before, after, self._targets, tuple(alternatives), context)
            snapshot = self._begin(utterance_id, request)
        self._deliver()
        return snapshot

    def supersede(self, utterance_id: str, text: str) -> ReviewSnapshot:
        """Replace unlocked text and discard the prior text’s alternatives. A locked display stays unchanged."""
        if not isinstance(utterance_id, str) or not utterance_id or not isinstance(text, str):
            raise ValueError("Expected an utterance ID and a text")
        with self._changed:
            known = self._utterances.get(utterance_id)
            if known is not None and utterance_id in self._locked:
                return known.snapshot(locked=True)
            request = (replace(known.request, text=text, alternatives=()) if known is not None
                       else ReviewRequest(text, terms=self._targets))
            snapshot = self._begin(utterance_id, request)
        self._deliver()
        return snapshot

    def cancel(self, utterance_id: str | None = None) -> None:
        """Stop the reviews that still run, or one of them. An edit that is already shown stays: undo() removes it."""
        with self._changed:
            for name in list(self._open) if utterance_id is None else [utterance_id]:
                if name in self._open:
                    self._settle(self._open[name], "skipped", None)
        self._deliver()

    def lock(self, utterance_id: str) -> ReviewSnapshot:
        """Keep the displayed text and prevent further review or undo, even if the final is still coming."""
        if not isinstance(utterance_id, str) or not utterance_id:
            raise ValueError("Expected an utterance ID")
        with self._changed:
            self._locked[utterance_id] = None
            if len(self._locked) > _MAX_KEPT:
                self._locked.popitem(last=False)
            if utterance_id in self._open:
                self._settle(self._open[utterance_id], "skipped", None)
            snapshot = self.snapshot(utterance_id)
        self._deliver()
        return snapshot

    def undo(self, utterance_id: str) -> ReviewSnapshot:
        return self._show(utterance_id, True)

    def redo(self, utterance_id: str) -> ReviewSnapshot:
        return self._show(utterance_id, False)

    def snapshot(self, utterance_id: str) -> ReviewSnapshot:
        with self._changed:
            known = self._utterances.get(utterance_id)
            if known is not None:
                return known.snapshot(utterance_id in self._locked)
            return ReviewSnapshot(utterance_id, "listening", "", "", (), None, False, False)

    def wait(self, timeout: float | None = None) -> bool:
        """Wait until no review runs and on_change has returned. False when the time is over first."""
        me = threading.get_ident()
        with self._changed:
            inside = self._speaker == me
            self._speaker_waits += inside
            self._changed.notify_all()
            try:
                return self._changed.wait_for(lambda: not self._open and (inside or not (self._outbox or self._speaker)), timeout)
            finally:
                self._speaker_waits -= inside

    def stats(self) -> dict[str, int]:
        with self._changed:
            return {**self._counts, "pending": len(self._open)}

    def close(self) -> None:
        """Cancel what runs. Shown edits, undo() and redo() stay. A call of the reviewer that hangs is left behind."""
        self.cancel()
        with self._changed:
            self._closed = True
            self._changed.notify_all()

    # Everything with a leading underscore below, except _deliver, _show and the two loops, needs the lock.

    def _begin(self, name: str, request: ReviewRequest) -> ReviewSnapshot:
        if self._closed:
            raise RuntimeError("This controller is closed")
        utterance = self._utterances.get(name)
        if utterance is None:
            utterance = self._utterances[name] = _Utterance(name, request)
            if len(self._utterances) > _MAX_KEPT:
                oldest = next((key for key in self._utterances if key not in self._open and key != name), None)
                if oldest is not None:
                    del self._utterances[oldest]
        else:
            utterance.start(request)
            self._open.pop(name, None)
        self._counts["committed"] += 1
        self._waiting = deque(item for item in self._waiting if item[0].request is item[1] and item[0].state == "committed")
        if name in self._locked or len(self._waiting) >= self._max_pending:
            self._settle(utterance, "skipped", None if name in self._locked else "review-busy")
            return utterance.snapshot(utterance.id in self._locked)
        utterance.deadline = monotonic() + self._timeout
        self._open[name] = utterance
        self._waiting.append((utterance, request))
        self._tell(utterance)
        if not self._threads:
            self._threads = [threading.Thread(target=target, name=f"local-voice-review-{target.__name__[1:]}", daemon=True)
                             for target in (self._work, self._watch)]
            for thread in self._threads:
                thread.start()
        return utterance.snapshot(utterance.id in self._locked)

    def _settle(self, utterance: _Utterance, state: ReviewState, error: ReviewErrorCode | None, outcome: ReviewOutcome | None = None) -> None:
        utterance.state, utterance.error = state, error
        self._open.pop(utterance.id, None)
        self._counts[state] += 1
        if error is not None:
            self._counts["timeouts" if error == "review-timeout" else error.removeprefix("review-")] += 1
        if outcome is not None:
            utterance.outcome = outcome
            self._counts["applied_edits"] += len(outcome.edits)
            self._counts["rejected_edits"] += len(outcome.rejected)
        self._tell(utterance)

    def _tell(self, utterance: _Utterance) -> None:
        if self._on_change is not None:
            self._outbox.append(utterance.snapshot(utterance.id in self._locked))
        self._changed.notify_all()

    def _deliver(self) -> None:
        """Call on_change without the lock. One thread at a time does it for all, so that the order stays."""
        while True:
            with self._changed:
                if self._speaker is not None or not self._outbox:
                    return
                self._speaker, snapshot = threading.get_ident(), self._outbox.popleft()
            failed = False
            try:
                self._on_change(snapshot)  # type: ignore[misc]
            except Exception:
                failed = True
            except BaseException:  # SystemExit, for example. It ends a thread of the host, but not one of the two here.
                failed = True
                if threading.current_thread() not in self._threads:
                    raise
            finally:
                with self._changed:
                    self._speaker = None
                    self._counts["callback_errors"] += failed
                    self._changed.notify_all()

    def _show(self, name: str, undone: bool) -> ReviewSnapshot:
        with self._changed:
            utterance = self._utterances.get(name)
            if name in self._locked or utterance is None or not utterance.outcome.edits or utterance.undone == undone:
                return self.snapshot(name)
            utterance.undone = undone
            self._tell(utterance)
            snapshot = utterance.snapshot(utterance.id in self._locked)
        self._deliver()
        return snapshot

    def _work(self) -> None:
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._waiting or self._closed)
                if self._closed:
                    return
                utterance, request = self._waiting.popleft()
                if utterance.request is not request or utterance.state != "committed":
                    continue
                utterance.state = "reviewing"
                self._tell(utterance)
            self._deliver()

            def is_over() -> bool:
                return utterance.request is not request or utterance.state != "reviewing"

            with self._changed:  # Another thread can be the one that calls on_change. It may end this review, so its call comes first.
                self._changed.wait_for(lambda: is_over() or self._speaker_waits or not (self._outbox or self._speaker))
                if is_over():
                    continue
            state, error, outcome = _judge(request, self._reviewer, self._pairs)
            with self._changed:
                if is_over():
                    self._counts["late"] += 1
                elif monotonic() > utterance.deadline:
                    self._counts["late"] += 1
                    self._settle(utterance, "skipped", "review-timeout")
                else:
                    self._settle(utterance, state, error, outcome)
            self._deliver()

    def _watch(self) -> None:
        """Ends the reviews that take too long, also while the reviewer hangs."""
        while True:
            with self._changed:
                if self._closed:
                    return
                now = monotonic()
                for utterance in [item for item in self._open.values() if item.deadline <= now]:
                    self._settle(utterance, "skipped", "review-timeout")
                if not self._outbox:
                    self._changed.wait(min((item.deadline for item in self._open.values()), default=now + 3600) - now)
            self._deliver()


__all__ = [
    "ReviewController", "ReviewEdit", "ReviewErrorCode", "ReviewKind", "ReviewOutcome", "ReviewRejection", "ReviewRequest",
    "ReviewSnapshot", "ReviewState", "ReviewTerm", "Reviewer", "glossary_reviewer", "load_review_terms", "validate_review",
]
