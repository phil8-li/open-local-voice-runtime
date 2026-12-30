#!/usr/bin/env python3
"""Preview, final text, review, undo: how suggested fixes are shown beside the text that was recognized.

    python examples/review_live.py --demo             # Fixed events, at once. The same output each time.
    python examples/review_live.py                    # A live session at the speed of speech: about 7 seconds.
    python examples/review_live.py --terms mine.json  # With your own glossary.

A stand-in engine speaks, so it needs no model, no microphone and no package. It prints transcript text.
"""
from __future__ import annotations

import argparse
from array import array
from collections.abc import Iterator
import math
from pathlib import Path
import sys
import time

REPO_ROOT = Path(__file__).resolve().parent.parent
if (REPO_ROOT / "local_voice_runtime").is_dir():
    sys.path.insert(0, str(REPO_ROOT))

from local_voice_runtime import (  # noqa: E402
    SAMPLE_RATE, Commit, End, EngineInfo, EnergyVad, Event, LiveSession, Partial, Recognition, RecognitionRequest,
)
from local_voice_runtime.review import (  # noqa: E402
    ReviewController, ReviewSnapshot, ReviewTerm, glossary_reviewer, load_review_terms,
)

TERMS = (
    ReviewTerm("cooper netties", "Kubernetes", "homophone"),
    ReviewTerm("pool request", "pull request", "homophone"),
    ReviewTerm("road map", "roadmap", "spacing"),
)
SENTENCES = ("we in the cooper netties cluster", "the pool request is not ready before five")
WORD = SAMPLE_RATE // 4  # The stand-in engine hears one word in each 250 ms.


class DemoEngine:
    """Stands in for a model. Its text grows with the audio, like that of a real one."""

    info = EngineInfo("demo")

    def __init__(self) -> None:
        self._starts: list[int] = []

    def run(self, request: RecognitionRequest) -> Recognition:
        if not any(request.pcm):
            return Recognition("")  # The warm-up request is silence.
        if request.start_sample not in self._starts:
            self._starts.append(request.start_sample)
        words = SENTENCES[self._starts.index(request.start_sample) % len(SENTENCES)].split()
        return Recognition(" ".join(words[:max(1, len(request.pcm) // 2 // WORD)]))

    def close(self) -> None:
        pass


def fixed_events() -> Iterator[Event]:
    """What a session reports for the two sentences, without its clock and threads."""
    start = 0
    for index, sentence in enumerate(SENTENCES):
        words = sentence.split()
        end = start + len(words) * WORD
        for revision, count in enumerate((2, len(words) - 1), 1):
            yield Partial(start, start + count * WORD, index, revision, "", " ".join(words[:count]))
        yield Commit(start, end, index, "speech", 3, sentence)
        start = end
    yield End("completed", start, len(SENTENCES), 0)


def microphone() -> Iterator[bytes]:
    """A tone for each sentence, 20 ms at a time, when a microphone would deliver it."""
    track = [(0.4, 0)]
    for sentence in SENTENCES:
        track += [(len(sentence.split()) / 4 + 0.1, 9000), (1.2, 0)]
    pcm = array("h", (round(peak * math.sin(2 * math.pi * 220 * n / SAMPLE_RATE))
                      for seconds, peak in track for n in range(round(seconds * SAMPLE_RATE))))
    if sys.byteorder == "big":
        pcm.byteswap()
    data, size, started = pcm.tobytes(), SAMPLE_RATE // 25, time.monotonic()
    for at in range(0, len(data), size):
        yield data[at:at + size]
        time.sleep(max(0, started + (at + size) / 2 / SAMPLE_RATE - time.monotonic()))


def say(step: str, text: str) -> None:
    print(f"{step:<8}{text}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--demo", action="store_true", help="fixed events without waiting")
    parser.add_argument("--terms", metavar="FILE", help="a glossary in the format of --review-terms")
    args = parser.parse_args()
    try:
        terms = load_review_terms(args.terms) if args.terms else TERMS
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2

    shown: set[str] = set()

    def show_review(now: ReviewSnapshot) -> None:
        if now.state in ("reviewed", "unchanged", "skipped") and now.utterance_id not in shown:
            shown.add(now.utterance_id)
            fixes = ", ".join(f'"{edit.before}" -> "{edit.after}"' for edit in now.edits)
            say("review", f"{now.display_text}  ({fixes or now.error or now.state})")

    with ReviewController(glossary_reviewer(terms), on_change=show_review) as controller:
        def show(event: Event) -> None:
            if isinstance(event, Partial):
                say("preview", f"{event.stable}{event.pending}")
            elif isinstance(event, Commit) and event.kind == "speech":
                say("commit", event.text)
                controller.commit(str(event.index), event.text)
                if args.demo:
                    controller.wait()  # Only to print in one order. A host goes on, and gets the review when it is ready.

        if args.demo:
            for event in fixed_events():
                show(event)
        else:
            with LiveSession(DemoEngine, vad=EnergyVad(), on_event=show) as session:
                for pcm in microphone():
                    session.feed(pcm)
                if session.finish().state != "completed":
                    return 3
        controller.wait()
        first = next((name for name in sorted(shown, key=int) if controller.snapshot(name).can_undo), None)
        if first is not None:  # The other utterances keep their review.
            say("undo", controller.undo(first).display_text)
            say("redo", controller.redo(first).display_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
