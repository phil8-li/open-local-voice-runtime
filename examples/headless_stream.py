#!/usr/bin/env python3
"""Headless / UI-less Python voice stream consumer (zero second editor state).

Consumes live wire NDJSON events via stdin, --file, or --demo using:
  - parse_voice_stream_event
  - VoiceStreamTranscriptReducer
  - replay_voice_stream_events
  - probe_capabilities
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path and (REPO_ROOT / "local_voice.py").is_file():
    sys.path.insert(0, str(REPO_ROOT))

from local_voice import (  # noqa: E402
    VoiceStreamTranscriptReducer,
    parse_voice_stream_event,
    probe_capabilities,
    replay_voice_stream_events,
)

DEMO_RECORDING_ID = "rec-headless-py-1"


def build_demo_ndjson(recording_id: str = DEMO_RECORDING_ID) -> list[str]:
    """Build a synthetic code-switched NDJSON wire stream including adversarial frames."""
    events: list[object] = [
        {"type": "ready", "recordingId": recording_id},
        {
            "type": "transcript",
            "recordingId": recording_id,
            "segmentId": "seg-0",
            "revision": 1,
            "text": "打开 open local...",
            "isFinal": False,
            "detectedLanguage": "zh-en",
        },
        {
            "type": "transcript",
            "recordingId": "rec-stale-0",
            "segmentId": "seg-0",
            "revision": 99,
            "text": "stale recording final",
            "isFinal": True,
        },
        {
            "type": "transcript",
            "recordingId": recording_id,
            "segmentId": "seg-0",
            "revision": 2,
            "text": "打开 Open Local Voice Runtime 测试 Kubernetes",
            "isFinal": False,
            "detectedLanguage": "zh-en",
        },
        {
            "type": "transcript",
            "recordingId": recording_id,
            "segmentId": "seg-0",
            "revision": 1,
            "text": "out-of-order lower revision",
            "isFinal": False,
        },
        {
            "type": "transcript",
            "recordingId": recording_id,
            "segmentId": "seg-0",
            "revision": 3,
            "text": "打开 Open Local Voice Runtime 测试 Kubernetes 部署",
            "isFinal": True,
            "detectedLanguage": "zh-en",
            "timestamps": {"startMs": 0, "endMs": 1200},
        },
        {
            "type": "transcript",
            "recordingId": recording_id,
            "segmentId": "seg-0",
            "revision": 4,
            "text": "duplicate final overwrite",
            "isFinal": True,
        },
    ]
    serialized = [json.dumps(ev, ensure_ascii=False) for ev in events]
    # Place a malformed wire line before `end` so live invalid-frame rejection is exercised.
    serialized.append("{malformed-json")
    serialized.append(json.dumps({"type": "end", "recordingId": recording_id}, ensure_ascii=False))
    return serialized


class _BilingualDescriptor:
    provider = "synthetic-bilingual-zh-en"

    def capabilities(self) -> dict[str, object]:
        return {
            "provider": self.provider,
            "languages": {
                "en": {"status": "available"},
                "en-US": {"status": "available"},
                "zh": {"status": "available"},
                "zh-CN": {"status": "available"},
                "zh-en": {"status": "available"},
            },
            "hotwords": {"status": "available"},
            "timestamps": {"status": "available"},
        }


def find_abort_index(lines: Sequence[str], recording_id: str | None = None) -> int | None:
    """Locate the last accepted pre-final, pre-terminal interim event index for --abort.

    Stops scanning at the first terminal event (`end`/`error`) or the first accepted
    `isFinal: True` transcript for the active recording so late post-end interims can
    never shift the abort point past finalization.
    """
    probe_reducer = VoiceStreamTranscriptReducer(recording_id=recording_id)
    abort_index: int | None = None
    for idx, line in enumerate(lines):
        parsed = parse_voice_stream_event(line)
        if parsed is None:
            continue
        if recording_id is not None and parsed.get("recordingId") != recording_id:
            continue
        event_type = parsed["type"]
        if event_type in ("end", "error"):
            break
        if event_type == "transcript":
            accepted = probe_reducer(parsed)
            if accepted is None:
                continue
            if accepted["isFinal"]:
                break
            abort_index = idx
    if abort_index is None and lines:
        return 0
    return abort_index


def consume_ndjson_headlessly(
    lines: Sequence[str],
    *,
    recording_id: str | None = None,
    abort: bool = False,
) -> dict[str, Any]:
    """Parse, reduce, and replay wire NDJSON with zero UI and zero second editor state."""
    abort_index = find_abort_index(lines, recording_id) if abort else None

    parsed_count = 0
    invalid_frames = 0
    reducer = VoiceStreamTranscriptReducer(recording_id=recording_id)
    reduced_transcripts: list[dict[str, object]] = []
    stream_closed = False

    for idx, line in enumerate(lines):
        parsed = parse_voice_stream_event(line)
        if parsed is None:
            invalid_frames += 1
        else:
            parsed_count += 1
            if not stream_closed:
                matches_recording = recording_id is None or parsed.get("recordingId") == recording_id
                if matches_recording:
                    if parsed["type"] in ("end", "error"):
                        stream_closed = True
                    elif parsed["type"] == "transcript":
                        accepted = reducer(parsed)
                        if accepted is not None:
                            reduced_transcripts.append(accepted)
        if abort_index is not None and idx == abort_index:
            stream_closed = True

    replay = replay_voice_stream_events(
        lines,
        recording_id=recording_id,
        abort_after_event_index=abort_index,
    )

    return {
        "runtime": "python",
        "mode": "abort" if abort else "stop",
        "recordingId": recording_id,
        "abortIndex": abort_index,
        "parsedFrames": parsed_count,
        "invalidFrames": invalid_frames,
        "reducedTranscripts": reduced_transcripts,
        "replay": replay,
        "capabilities": {
            "defaultPocketSphinx": probe_capabilities(None).to_dict(),
            "customBilingual": probe_capabilities(_BilingualDescriptor()).to_dict(),
        },
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--demo", action="store_true", help="Consume built-in synthetic NDJSON stream")
    source.add_argument("--file", type=Path, help="Read NDJSON wire events from file (default: stdin)")
    parser.add_argument("--recording-id", help="Filter events to a specific recordingId")
    parser.add_argument("--abort", action="store_true", help="Abort mid-stream before final commit")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON summary")
    args = parser.parse_args(argv)

    if args.demo:
        recording_id = args.recording_id if args.recording_id is not None else DEMO_RECORDING_ID
        lines = build_demo_ndjson(recording_id)
    elif args.file is not None:
        recording_id = args.recording_id
        lines = [line.strip() for line in args.file.read_text(encoding="utf-8").splitlines() if line.strip()]
    else:
        recording_id = args.recording_id
        lines = [line.strip() for line in sys.stdin.read().splitlines() if line.strip()]

    report = consume_ndjson_headlessly(lines, recording_id=recording_id, abort=args.abort)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        replay = report["replay"]
        print(
            f"Headless Python consumer ({report['mode']}): "
            f"parsed={report['parsedFrames']}, invalid={report['invalidFrames']}, status={replay['status']}"
        )
        for ev in replay["interimHistory"]:
            print(f"  [interim rev={ev['revision']}] {ev['text']}")
        print(f"  [confirmed] {replay['confirmedText']!r} (rejections={replay['rejectedCounts']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
