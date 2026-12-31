"""The live session as a pure state machine: no clock, thread, lock or I/O.

Each input returns the actions the shell must run, in order. The shell answers a Submit with on_result
or on_failure, and a Store with on_stored or on_store_failed. Because time only enters as samples, every
order of results, speech, endpoints and cancellation can be replayed in a test.

    idle -> speaking -> trailing -> closing -> committed

At most one utterance is speaking or trailing. Any number can be closing; they commit in timeline order.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from itertools import islice
from math import log10
import re
from typing import Union

from local_voice import (
    VOICE_STREAM_MAX_LANGUAGE_LENGTH,
    VOICE_STREAM_MAX_TEXT_BYTES,
    VOICE_STREAM_MAX_TIMESTAMP_WORDS,
)

from .contracts import (
    SAMPLE_RATE,
    Commit,
    End,
    EndState,
    EngineInfo,
    ErrorCode,
    Event,
    LiveOptions,
    Partial,
    Problem,
    Recognition,
    StoredRecording,
    TimedWord,
    is_cjk,
)

ONSET = 0.5  # Two frames above this start an utterance, or continue one after silence.
RELEASE = 0.35  # A frame below this counts as silence.
IDLE_COMMIT_SECONDS = 30  # Long silence is committed in pieces, so the stored cursor moves.
FREE_SECONDS = 2.5  # Part of the buffer that waiting silence never fills, so the next chunk always finds room.
MAX_FINALS = 4  # Finals of one session at the engine host. The others wait here, in order.
MAX_ATTEMPTS = 2
MAX_WAITING_GAPS = 1024
WINDOW_SECONDS = 1.0  # In a long utterance a partial decodes about this much, and not everything again.
WINDOW_TAIL_SECONDS = 0.5  # The least audio that such a partial decodes.

HINTS: dict[ErrorCode, str] = {
    "engine-unavailable": "Install or free the engine, then call resume()",
    "engine-failed": "Call resume(), or resume(skip_utterance=True) to record a named gap",
    "engine-timeout": "Call resume(), or resume(skip_utterance=True) to record a named gap",
    "engine-stalled": "Wait for the running call and call resume(), or use isolation='process'",
    "storage-failed": "Free space, then call resume()",
}

# One CJK character, or one word with its leading space. Joining the units gives the text back.
_CJK = r"\u3000-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef\U00020000-\U0003ffff"
_UNIT = re.compile(rf"[{_CJK}]|\s*[^\s{_CJK}]+|\s+")


@dataclass(frozen=True)
class Submit:
    """Decode [start, end) and answer with the same job number."""

    job: int
    start: int
    end: int
    final: bool


@dataclass(frozen=True)
class Withdraw:
    """The result of this job is not wanted any more. A late answer is ignored."""

    job: int


@dataclass(frozen=True)
class Store:
    """Make this commit durable, then call on_stored(commit.index)."""

    commit: Commit


@dataclass(frozen=True)
class Emit:
    event: Event


@dataclass(frozen=True)
class Release:
    """No later request needs audio before this sample."""

    before_sample: int


Action = Union[Submit, Withdraw, Store, Emit, Release]


def split_units(text: str) -> list[str]:
    return _UNIT.findall(text)


def _words(units: list[str]) -> list[str]:
    """Units without case and without punctuation at their edges, for a comparison only."""
    words = (re.sub(r"^\W+|\W+$", "", unit).casefold() for unit in units)
    return [word for word in words if word]


def _common(a: list[str], b: list[str]) -> int:
    count = 0
    for left, right in zip(a, b):
        if left != right:
            break
        count += 1
    return count


def _glued(before: list[str], units: list[str]) -> list[str]:
    """The units of the next window as they follow `before`: the rule of join_transcript. Windows touch and never
    overlap, so a word that comes twice was said twice, and nothing is compared or removed."""
    if not before or not units or (is_cjk(before[-1][-1]) and is_cjk(units[0][0])):
        return units
    return split_units(" " + "".join(units))


class _Segment:
    """One future commit. A speech segment is ready when it has a result."""

    __slots__ = (
        "start", "end", "kind", "reason", "level", "forced", "index",
        "stable", "revision", "job", "attempts", "failure", "result", "onset", "voiced_end",
    )  # fmt: skip

    def __init__(self, start: int, end: int, kind: str) -> None:
        self.start, self.end, self.kind = start, end, kind
        self.onset, self.voiced_end = start, end
        self.reason: str | None = None
        self.level: float | None = None
        self.forced = False
        self.index = -1
        self.stable: list[str] = []
        self.revision = 0
        self.job: int | None = None
        self.attempts = 0
        self.failure: tuple[ErrorCode, str] | None = None
        self.result: Recognition | None = None

    @property
    def wants_engine(self) -> bool:
        return (
            self.kind == "speech"
            and self.job is None
            and self.result is None
            and self.attempts < MAX_ATTEMPTS
        )


class _Utterance:
    """The open utterance. `final` is set while it is trailing."""

    __slots__ = (
        "start", "onset", "voiced", "silence", "final", "job", "asked", "previous", "stable", "revision",
        "window", "anchor", "sealed", "ends", "voiced_end",
    )  # fmt: skip

    def __init__(self, start: int, onset: int, voiced: bool, silence: int) -> None:
        self.start, self.onset = start, onset
        self.voiced = voiced  # Only silence so far: nothing to decode.
        self.silence = silence  # Samples of silence at the end.
        self.final: _Segment | None = None
        self.job: int | None = None  # The running partial.
        self.asked = 0  # Where the last partial ended.
        self.voiced_end = onset  # Exclusive speech end at submission, even as more frames arrive.
        self.previous: list[str] = []
        self.stable: list[str] = []
        self.revision = 0
        self.window = start  # Where the last partial started.
        self.anchor = start  # Where the next one starts, until the window is too long.
        self.sealed: list[str] = []  # Preview of the audio before the anchor.
        self.ends: deque[tuple[int, list[str]]] = deque()  # Where the anchor can move: end and text of partials.


class LiveCore:
    def __init__(
        self,
        options: LiveOptions,
        info: EngineInfo,
        frame_samples: int,
        start: StoredRecording,
    ) -> None:
        per_ms = SAMPLE_RATE // 1000
        self._limit = int(min(options.max_utterance_s, info.max_seconds) * SAMPLE_RATE)
        if frame_samples < 1 or self._limit < 8 * frame_samples:
            raise ValueError("The engine limit must hold at least 8 detector frames")
        self._options = options
        self._streaming = info.streaming
        self._pre_roll = min(options.pre_roll_ms * per_ms, self._limit // 4)
        self._first_partial = options.first_partial_ms * per_ms
        self._interval = max(1, options.partial_interval_ms * per_ms)  # Never the same audio twice.
        self._full = int(options.partial_full_s * SAMPLE_RATE)
        self._window_size = int(WINDOW_SECONDS * SAMPLE_RATE)
        self._window_tail = int(WINDOW_TAIL_SECONDS * SAMPLE_RATE)
        self._endpoint = options.endpoint_ms * per_ms
        # With 0 the final starts at the endpoint: trailing never begins earlier.
        self._speculate = options.speculate_ms * per_ms or self._endpoint
        self._hold = int((options.max_buffered_s - FREE_SECONDS) * SAMPLE_RATE)  # Always above the length limit.
        self._idle = min(IDLE_COMMIT_SECONDS * SAMPLE_RATE, self._hold)
        self._frame = frame_samples
        self._now = self._floor = self.confirmed = start.confirmed_sample  # Floor: start of audio without a segment.
        self._assigned = self.commits = start.next_index
        self.gaps = 0
        self.ended = False
        self.problem: Problem | None = None
        self.late_results = self.partial_failures = self.retries = self.revised = self.detector_errors = 0
        self._frames: deque[tuple[int, int, float, int]] = deque()  # start, end, probability, peak; from the floor on.
        self._above = self._above_from = 0
        self._open: _Utterance | None = None
        self._queue: deque[_Segment] = deque()
        self._storing: Commit | None = None
        self._jobs: dict[int, _Segment | _Utterance] = {}
        self._job = 0
        self._finishing = False

    def voiced_end(self, job: int) -> int | None:
        """Exclusive end of speech for a pending decode, without detector silence."""
        owner = self._jobs.get(job)
        return owner.voiced_end if owner is not None else None

    def utterance_onset(self, job: int) -> int | None:
        """First speech sample, excluding pre-roll. A withdrawn job has no position."""
        owner = self._jobs.get(job)
        return owner.onset if owner is not None else None

    # Inputs

    def on_frame(self, probability: float, peak: int, samples: int) -> list[Action]:
        """One detector frame, in order. Only the last frame before a gap, flush or the end may be short."""
        actions: list[Action] = []
        if self.ended or self._finishing:
            return actions
        if not 0 <= probability <= 1:  # Not a probability. NaN counts as speech: a broken detector drops nothing.
            self.detector_errors += 1
            probability = 1.0 if probability != probability else min(1.0, max(0.0, probability))
        begin = self._now
        now = self._now = begin + samples
        self._frames.append((begin, now, probability, peak))
        if probability > ONSET:
            if not self._above:
                self._above_from = begin
            self._above += 1
        else:
            self._above = 0
        utterance = self._open
        if utterance is None:
            if self._above >= 2:
                start = max(self._floor, self._above_from - self._pre_roll)
                self._silence(start)
                self._open = _Utterance(start, self._above_from, True, 0)
            elif not self._above and now - self._floor >= self._idle:
                self._silence(now - self._pre_roll)
        elif utterance.final is None:
            if probability < RELEASE:
                utterance.silence += samples
            else:
                if not utterance.voiced:
                    utterance = self._speak_again(begin)
                utterance.silence = 0
            if utterance.silence >= self._endpoint:
                self._close(actions)
            elif utterance.voiced and utterance.silence >= self._speculate:
                self._withdraw(utterance, actions)
                utterance.final = self._speech(utterance, now)
        else:
            # Trailing: one loud frame is not speech, so only a second one stops the endpoint clock.
            utterance.silence += samples
            if self._above >= 2:
                self._withdraw(utterance.final, actions)
                utterance.final, utterance.silence = None, 0
            elif utterance.silence >= self._endpoint or now - utterance.start >= self._hold:
                self._close(actions)
        while (
            self._open is not None
            and self._open.final is None
            and self._now + self._frame > self._open.start + self._limit
        ):
            self._cut(actions)
        self._advance(actions)
        return actions

    def on_gap(self, samples: int, reason: str) -> list[Action]:
        """Audio that was never captured. It closes the open utterance: no request spans a gap."""
        actions: list[Action] = []
        if self.ended or self._finishing or samples < 1:
            return actions
        if self._open is not None:
            self._close(actions)
        self._silence(self._now)
        self._now += samples
        last = self._queue[-1] if self._queue else None
        if (
            last is not None
            and last.kind == "gap"
            and (self._storing is None or self._storing.index != last.index)
            and (last.reason == reason or len(self._queue) >= MAX_WAITING_GAPS)
        ):
            last.end = self._now
        else:
            gap = _Segment(self._floor, self._now, "gap")
            gap.reason = reason
            self._append(gap)
        self._floor, self._above = self._now, 0
        self._frames.clear()
        self._advance(actions)
        return actions

    def on_flush(self) -> list[Action]:
        """Close up to the current sample without a gap or an endpoint wait. More audio may follow."""
        actions: list[Action] = []
        if self.ended or self._finishing:
            return actions
        if self._open is not None:
            self._close(actions)
        self._silence(self._now)
        self._above = 0
        self._frames.clear()
        self._advance(actions)
        return actions

    def on_result(self, job: int, result: Recognition) -> list[Action]:
        owner = self._jobs.pop(job, None)
        if owner is None:
            self.late_results += 1
            return []
        size = owner.asked - owner.window if isinstance(owner, _Utterance) else owner.end - owner.start
        if not _valid(result, size):
            return self._failed(owner, "engine-failed", "invalid-result")
        actions: list[Action] = []
        owner.job = None
        if isinstance(owner, _Segment):
            owner.result, owner.failure = result, None
        else:
            self._partial(owner, result, actions)
        self._advance(actions)
        return actions

    def on_failure(self, job: int, code: ErrorCode, detail: str) -> list[Action]:
        owner = self._jobs.pop(job, None)
        if owner is None:
            self.late_results += 1
            return []
        return self._failed(owner, code, detail)

    def on_stored(self, index: int) -> list[Action]:
        commit = self._storing
        if self.ended or commit is None or commit.index != index:
            return []
        self._storing = None
        self._queue.popleft()
        self.confirmed = commit.end_sample
        self.commits = index + 1
        self.gaps += commit.kind == "gap"
        self.revised += commit.revised
        actions: list[Action] = [Emit(commit), Release(commit.end_sample)]
        self._advance(actions)
        return actions

    def on_store_failed(self, index: int, detail: str) -> list[Action]:
        """Also for the end record, with the index after the last commit. The audio stays in memory."""
        if self._storing is not None and self._storing.index == index:
            self._storing = None
        elif self.ended and index == self.commits:
            self.ended = False
        else:
            return []
        return [self._block("storage-failed", detail)]

    def on_resume(self, skip_utterance: bool) -> list[Action]:
        problem = self.problem
        if self.ended or problem is None:
            return []
        self.problem = None
        head = self._queue[0] if self._queue else None
        if skip_utterance and head is not None and head.failure is not None:
            head.kind, head.reason = "gap", "engine-failed"
        final = self._open.final if self._open is not None else None
        for segment in (*self._queue, *((final,) if final is not None else ())):
            segment.attempts, segment.failure = 0, None
        actions: list[Action] = []
        self._advance(actions)
        return actions

    def on_finish(self) -> list[Action]:
        """No more input. The open utterance closes now, and End follows the last commit."""
        actions: list[Action] = []
        if self.ended or self._finishing:
            return actions
        self._finishing = True
        if self._open is not None:
            self._close(actions)
        self._silence(self._now)
        self._advance(actions)
        return actions

    def on_cancel(self, state: EndState = "cancelled") -> list[Action]:
        if self.ended:
            return []
        self.ended = True
        actions: list[Action] = [Withdraw(job) for job in self._jobs]
        self._jobs.clear()
        self._queue.clear()
        self._frames.clear()
        self._open = self._storing = None
        actions.append(Emit(End(state, self._now, self.commits, self.gaps)))
        return actions

    # Transitions

    def _append(self, segment: _Segment) -> None:
        segment.index = self._assigned
        self._assigned += 1
        self._queue.append(segment)

    def _silence(self, end: int) -> None:
        if end <= self._floor:
            return
        peak = 0
        for begin, _, _, value in self._frames:
            if begin >= end:
                break
            peak = max(peak, value)
        segment = _Segment(self._floor, end, "silence")
        # Digital silence has no level in dB. Half a step of PCM16 stands for it: -96.3.
        segment.level = round(20 * log10(max(peak, 0.5) / 32768), 1)
        self._append(segment)
        self._move_floor(end)

    def _move_floor(self, sample: int) -> None:
        self._floor = sample
        frames = self._frames
        while frames and frames[0][1] <= sample:
            frames.popleft()

    def _speech(self, utterance: _Utterance, end: int) -> _Segment:
        segment = _Segment(utterance.start, end, "speech")
        segment.onset = utterance.onset
        if end == self._now:
            segment.voiced_end = end - utterance.silence
        else:  # A forced cut may be inside a quiet interval followed by speech.
            for begin, stop, probability, _ in reversed(self._frames):
                if begin < end and probability >= RELEASE:
                    segment.voiced_end = min(end, stop)
                    break
        return segment

    def _close(self, actions: list[Action]) -> None:
        """The final covers [start, end of its decode). Silence after it stays with the floor."""
        utterance = self._open
        assert utterance is not None
        self._open = None
        self._withdraw(utterance, actions)
        final = utterance.final
        if final is None and utterance.voiced:
            final = self._speech(utterance, self._now)
        if final is not None:  # Otherwise a forced cut left only silence, and the floor is its start.
            self._queue_speech(utterance, final)

    def _queue_speech(self, utterance: _Utterance, final: _Segment) -> None:
        final.stable, final.revision = utterance.stable, utterance.revision
        self._append(final)
        self._move_floor(final.end)

    def _cut(self, actions: list[Action]) -> None:
        """Length limit. Cut at the quietest three frames in the last 40%, without overlap."""
        utterance = self._open
        assert utterance is not None
        if not utterance.voiced:  # Silence after an earlier cut: the floor is still its start.
            self._open = None
            return
        self._withdraw(utterance, actions)
        low, high = utterance.start + self._limit * 3 // 5, utterance.start + self._limit
        frames = list(self._frames)
        cut, best = min(high, self._now), (2.0, 2.0)
        for i, (begin, end, probability, _) in enumerate(frames):
            middle = (begin + end) // 2
            if low <= middle <= high:
                near = frames[max(0, i - 1) : i + 2]
                # A one-frame dip gives three windows the same mean: prefer its own frame, then the latest.
                score = (sum(frame[2] for frame in near) / len(near), probability)
                if score <= best:
                    cut, best = middle, score
        final = self._speech(utterance, cut)
        final.forced = True
        self._queue_speech(utterance, final)
        loud = next((frame[0] for frame in self._frames if frame[2] >= RELEASE), None)
        if loud is None:
            self._open = _Utterance(cut, cut, False, min(utterance.silence, self._now - cut))
        else:
            self._speak_again(loud).silence = utterance.silence

    def _speak_again(self, loud: int) -> _Utterance:
        """After a forced cut the next utterance starts at the cut. But when the pause before its first loud
        frame is so long that the next cut could fall inside it, that pause is silence and not speech."""
        start = onset = self._floor
        if loud - start >= self._limit * 3 // 5:
            start, onset = loud - self._pre_roll, loud
            self._silence(start)
        self._open = _Utterance(start, onset, True, 0)
        return self._open

    def _window(self, utterance: _Utterance, end: int) -> int:
        """Where a partial up to `end` starts. A long utterance is not decoded from its start again and again: the
        window moves to the end of an earlier partial, and the text up to there stays as it was. The final does
        not use this. It decodes the whole utterance, so what a cut does to a word stays in the preview."""
        if self._streaming or end - utterance.start <= self._full:
            return utterance.start
        ends = utterance.ends
        if end - utterance.anchor > self._window_size and ends and end - ends[0][0] >= self._window_tail:
            while len(ends) > 1 and end - ends[1][0] >= self._window_tail:
                ends.popleft()
            utterance.anchor, units = ends[0]
            utterance.sealed = utterance.sealed + _glued(utterance.sealed, units)
            ends.clear()  # The others began at the old anchor.
        return utterance.anchor

    def _partial(self, utterance: _Utterance, result: Recognition, actions: list[Action]) -> None:
        units = split_units(result.text.strip())
        if not self._streaming:  # Incremental decoders need no history of rolling windows.
            ends = utterance.ends
            ends.append((utterance.asked, units))
            while len(ends) > 1 and utterance.asked - ends[1][0] >= self._window_tail:
                ends.popleft()  # A later end is always the better one.
        if utterance.window > utterance.start:
            units = utterance.sealed + _glued(utterance.sealed, units)
            utterance.previous = []  # Stable text grows only from a decode of the whole utterance.
            if not fits("".join(units), VOICE_STREAM_MAX_TEXT_BYTES):  # Each window fits, all together do not.
                self.partial_failures += 1
                return
        if not units and not utterance.revision:
            return
        stable = utterance.stable
        size = _common(utterance.previous, units) - self._options.stable_holdback
        if size > len(stable) and units[: len(stable)] == stable:
            stable = utterance.stable = units[:size]
        utterance.previous = units
        actions.append(
            Emit(
                Partial(
                    utterance.start,
                    utterance.asked,
                    self._assigned,
                    utterance.revision,
                    "".join(stable),
                    "".join(units[len(stable) :]),
                    result.language,
                )
            )
        )
        utterance.revision += 1

    def _failed(
        self, owner: _Segment | _Utterance, code: ErrorCode, detail: str
    ) -> list[Action]:
        owner.job = None
        actions: list[Action] = []
        if isinstance(owner, _Segment):
            owner.attempts += 1
            owner.failure = (code, detail)
            self.retries += owner.attempts < MAX_ATTEMPTS
        else:
            self.partial_failures += 1  # The next one follows after a normal interval.
        self._advance(actions)
        return actions

    def _block(self, code: ErrorCode, detail: str) -> Emit:
        self.problem = Problem(code, detail, True, self.confirmed, HINTS[code])
        return Emit(self.problem)

    def _withdraw(self, owner: _Segment | _Utterance, actions: list[Action]) -> None:
        if owner.job is not None:
            del self._jobs[owner.job]
            actions.append(Withdraw(owner.job))
            owner.job = None

    def _submit(self, owner: _Segment | _Utterance, end: int, final: bool) -> Submit:
        self._job += 1
        owner.job = self._job
        self._jobs[self._job] = owner
        return Submit(self._job, owner.start if final else owner.window, end, final)

    def _advance(self, actions: list[Action]) -> None:
        """Store the head, keep the engine busy, and end when nothing is left."""
        if self.problem is not None:
            return
        queue, utterance = self._queue, self._open
        if queue:
            head = queue[0]
            if head.failure is not None and head.attempts >= MAX_ATTEMPTS:
                # Everything before it is stored, so the failed utterance is the retry position.
                actions.append(self._block(*head.failure))
                return
            if self._storing is None and (head.kind != "speech" or head.result is not None):
                self._storing = self._commit(head)
                actions.append(Store(self._storing))
            for segment in islice(queue, MAX_FINALS):
                if segment.wants_engine:
                    actions.append(self._submit(segment, segment.end, True))
        elif self._finishing:
            self.ended = True
            actions.append(Emit(End("completed", self._now, self.commits, self.gaps)))
            return
        if utterance is None:
            return
        final = utterance.final
        if final is not None:
            if final.wants_engine and len(queue) < MAX_FINALS:
                actions.append(self._submit(final, final.end, True))
        elif (
            self._options.partials
            and utterance.voiced
            and not self._jobs
            and len(queue) <= MAX_FINALS  # Otherwise a final can still wait here.
            and self._now - utterance.onset >= self._first_partial
            and self._now - max(utterance.asked, utterance.start) >= self._interval
        ):
            utterance.asked = self._now
            utterance.voiced_end = self._now - utterance.silence
            utterance.window = self._window(utterance, self._now)
            actions.append(self._submit(utterance, self._now, False))

    def _commit(self, segment: _Segment) -> Commit:
        start, end, index = segment.start, segment.end, segment.index
        if segment.kind == "gap":
            return Commit(start, end, index, "gap", segment.revision, reason=segment.reason)
        if segment.kind == "silence":
            return Commit(start, end, index, "silence", level_dbfs=segment.level)
        result = segment.result
        assert result is not None
        text = result.text.strip()
        stable = _words(segment.stable)
        return Commit(
            start,
            end,
            index,
            "speech",
            segment.revision,
            text,
            tuple(
                TimedWord(start + word.start_sample, start + word.end_sample, word.text, word.event_id)
                for word in result.words
            ),
            result.language,
            forced=segment.forced,
            alternatives=result.alternatives,
            revised=_words(split_units(text))[: len(stable)] != stable,
        )


def _valid(result: object, samples: int) -> bool:
    """A result that no store or wire can hold is an engine failure. It must not end the recording."""
    return (
        isinstance(result, Recognition)
        and fits(result.text, VOICE_STREAM_MAX_TEXT_BYTES)
        and isinstance(result.alternatives, tuple)
        and len(result.alternatives) <= 8
        and all(fits(text, VOICE_STREAM_MAX_TEXT_BYTES) for text in result.alternatives)
        and (result.language is None or fits(result.language, VOICE_STREAM_MAX_LANGUAGE_LENGTH))
        and isinstance(result.words, (tuple, list))
        and len(result.words) <= VOICE_STREAM_MAX_TIMESTAMP_WORDS
        and all(
            isinstance(word, TimedWord)
            and isinstance(word.text, str)
            and type(word.start_sample) is int
            and type(word.end_sample) is int
            and 0 <= word.start_sample < word.end_sample <= samples
            for word in result.words
        )
        and fits("".join(word.text for word in result.words), VOICE_STREAM_MAX_TEXT_BYTES)
    )


def fits(value: object, limit: int) -> bool:
    """Text that UTF-8 can hold in `limit` bytes."""
    try:
        return isinstance(value, str) and len(value.encode()) <= limit
    except UnicodeEncodeError:  # Half of a surrogate pair.
        return False
