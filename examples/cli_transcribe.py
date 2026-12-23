#!/usr/bin/env python3
"""Standalone CLI transcription consumer example (zero editor dependency).

Usage:
  python3 examples/cli_transcribe.py --demo [--abort] [--json]
  python3 examples/cli_transcribe.py --capabilities [--json]
  python3 examples/cli_transcribe.py path/to/clip.wav [--json]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
from typing import Any, Sequence
import wave

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path and (REPO_ROOT / "local_voice.py").is_file():
    sys.path.insert(0, str(REPO_ROOT))

from local_voice import (  # noqa: E402
    DecodeSession,
    InvalidAudioError,
    SAMPLE_RATE,
    SAMPLE_WIDTH,
    probe_capabilities,
    replay_voice_stream_events,
    transcribe,
)

DEMO_HOTWORDS = ("Open Local Voice Runtime", "Kubernetes")
DEMO_INTERIM_1 = "打开 open local..."
DEMO_INTERIM_2 = "打开 Open Local Voice Runtime 测试 Kubernetes"
DEMO_FINAL = "打开 Open Local Voice Runtime 测试 Kubernetes 部署"


def _synthesize_demo_pcm(duration_seconds: float = 1.2) -> bytes:
    """Create a deterministic 16 kHz mono 16-bit LE PCM buffer (zero external audio)."""
    sample_count = int(SAMPLE_RATE * duration_seconds)
    buf = bytearray(sample_count * SAMPLE_WIDTH)
    for i in range(sample_count):
        t = i / SAMPLE_RATE
        env = 0.5 * (1.0 - math.cos(2.0 * math.pi * i / max(1, sample_count - 1)))
        sample = int(round(11000.0 * env * math.sin(2.0 * math.pi * 260.0 * t)))
        struct.pack_into("<h", buf, i * SAMPLE_WIDTH, max(-32767, min(32767, sample)))
    return bytes(buf)


def _split_odd_chunks(pcm: bytes, pattern: Sequence[int] = (319, 321)) -> list[bytes]:
    chunks: list[bytes] = []
    offset = 0
    step = 0
    while offset < len(pcm):
        size = pattern[step % len(pattern)]
        chunks.append(pcm[offset : offset + size])
        offset += size
        step += 1
    return chunks


class SyntheticBilingualProvider:
    """Deterministic bilingual zh-en recognizer for terminal streaming demos."""

    provider = "synthetic-bilingual-zh-en"

    def __init__(self, total_bytes: int) -> None:
        self._phase1 = max(SAMPLE_WIDTH, total_bytes // 6)
        self._phase2 = max(self._phase1 + SAMPLE_WIDTH, (total_bytes * 2) // 3)
        self._hotwords: set[str] = set()
        self._received = bytearray()
        self._ended = False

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

    def set_hotwords(self, hotwords: Sequence[str]) -> bool:
        self._hotwords = {w for w in hotwords if isinstance(w, str) and w.strip()}
        return True

    def start_utt(self) -> None:
        self._received.clear()
        self._ended = False

    def process_raw(self, data: bytes, no_search: bool, full_utt: bool) -> None:
        del no_search, full_utt
        self._received.extend(data)

    def end_utt(self) -> None:
        self._ended = True

    def partial_hyp(self) -> SimpleNamespace | None:
        seen = len(self._received)
        if seen < self._phase1:
            return None
        if seen < self._phase2:
            return SimpleNamespace(hypstr=DEMO_INTERIM_1)
        if "Open Local Voice Runtime" in self._hotwords and "Kubernetes" in self._hotwords:
            return SimpleNamespace(hypstr=DEMO_INTERIM_2)
        return SimpleNamespace(hypstr="打开 open local voice runtime 测试 k8s")

    def hyp(self) -> SimpleNamespace | None:
        if not self._ended:
            return self.partial_hyp()
        if not self._received:
            return None
        if "Open Local Voice Runtime" in self._hotwords and "Kubernetes" in self._hotwords:
            return SimpleNamespace(hypstr=DEMO_FINAL)
        return SimpleNamespace(hypstr="打开 open local voice runtime 测试 k8s 部署")

    def hyp_timestamps(self) -> dict[str, object]:
        if self._ended:
            return {"startMs": 0, "endMs": 1200}
        return {"startMs": 0, "endMs": 400 if len(self._received) < self._phase2 else 900}


def run_capabilities_mode() -> dict[str, Any]:
    """Probe default PocketSphinx capabilities alongside a custom bilingual provider."""
    default_caps = probe_capabilities(None)
    custom_caps = probe_capabilities(SyntheticBilingualProvider(38_400))
    return {
        "mode": "capabilities",
        "default_provider": default_caps.to_dict(),
        "custom_bilingual_provider": custom_caps.to_dict(),
        "checks": {
            "pocketsphinx_en_available": default_caps.supports_language("en") and default_caps.supports_language("en-US"),
            "pocketsphinx_zh_unavailable": (
                not default_caps.supports_language("zh")
                and not default_caps.supports_language("zh-CN")
                and not default_caps.supports_language("zh-en")
            ),
            "custom_bilingual_zh_en_available": (
                custom_caps.supports_language("zh-en")
                and custom_caps.supports_hotwords()
                and custom_caps.supports_timestamps()
            ),
        },
    }


def run_demo_mode(*, abort: bool = False, quiet: bool = False) -> dict[str, Any]:
    """Run a terminal-only Chinese-English code-switched streaming session over split PCM."""
    pcm = _synthesize_demo_pcm()
    chunks = _split_odd_chunks(pcm)
    split_1 = max(1, len(chunks) // 3)
    if split_1 % 2 == 0 and split_1 > 1:
        split_1 -= 1
    split_2 = max(split_1 + 1, (len(chunks) * 3) // 4)

    recording_id = "rec-cli-demo-abort" if abort else "rec-cli-demo-stop"
    recognizer = SyntheticBilingualProvider(len(pcm))
    events: list[dict[str, object]] = []
    release_calls = 0

    def on_event(event: dict[str, object]) -> None:
        events.append(event)
        if quiet:
            return
        if event["type"] == "transcript":
            label = "final" if event["isFinal"] else "interim"
            print(f"[{label} rev={event['revision']}] {event['text']}")
        elif event["type"] == "end":
            print("[end] stream finished cleanly")
        elif event["type"] == "error":
            print(f"[error] code={event['code']} (uncommitted text discarded)")

    def on_release() -> None:
        nonlocal release_calls
        release_calls += 1

    session = DecodeSession(
        recognizer,
        recording_id=recording_id,
        segment_id="seg-0",
        detected_language="zh-en",
        on_event=on_event,
        on_release=on_release,
        emit_interim=True,
        hotwords=DEMO_HOTWORDS,
    )

    def feed_batch(batch: Sequence[bytes]) -> None:
        for chunk in batch:
            while not session.feed(chunk):
                session.drain()
        session.drain()

    feed_batch(chunks[:split_1])
    feed_batch(chunks[split_1:split_2])

    if abort:
        outcome = session.abort("user-aborted")
    else:
        feed_batch(chunks[split_2:])
        outcome = session.stop()

    ndjson = [json.dumps(ev, ensure_ascii=False) for ev in events]
    replay = replay_voice_stream_events(ndjson, recording_id=recording_id)

    return {
        "mode": "demo",
        "sample_origin": "synthetic",
        "action": "abort" if abort else "stop",
        "recording_id": recording_id,
        "pcm_bytes": len(pcm),
        "pcm_sha256": hashlib.sha256(pcm).hexdigest(),
        "odd_byte_chunks": sum(1 for c in chunks if len(c) % SAMPLE_WIDTH != 0),
        "release_calls": release_calls,
        "outcome_status": outcome.status,
        "interim_history": [ev["text"] for ev in replay["interimHistory"]],
        "confirmed_segments": replay["confirmedSegments"],
        "confirmed_text": replay["confirmedText"],
        "replay_status": replay["status"],
        "events": events,
    }


def run_wav_mode(wav_path: Path) -> dict[str, Any]:
    """Transcribe a mono 16 kHz 16-bit PCM WAV file via local_voice.transcribe()."""
    text = transcribe(wav_path)
    return {
        "mode": "wav",
        "path": str(wav_path),
        "text": text,
    }


def _print_capabilities(report: dict[str, Any]) -> None:
    for label, key in (
        ("Default PocketSphinx provider", "default_provider"),
        ("Custom bilingual provider (synthetic demo)", "custom_bilingual_provider"),
    ):
        caps = report[key]
        print(f"=== {label}: {caps['provider']} ===")
        for lang, detail in caps["languages"].items():
            reason = f" ({detail['reason']})" if "reason" in detail else ""
            print(f"  language {lang:<5}: {detail['status']}{reason}")
        for feature in ("hotwords", "timestamps"):
            detail = caps[feature]
            reason = f" ({detail['reason']})" if "reason" in detail else ""
            print(f"  {feature:<14}: {detail['status']}{reason}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode_group = parser.add_mutually_exclusive_group(required=True)
    mode_group.add_argument("wav", nargs="?", type=Path, help="Mono 16 kHz 16-bit PCM WAV clip")
    mode_group.add_argument(
        "--demo",
        action="store_true",
        help="Run deterministic synthetic zh-en streaming demo over split odd-byte PCM",
    )
    mode_group.add_argument(
        "--capabilities",
        action="store_true",
        help="Probe default PocketSphinx and custom bilingual provider capabilities",
    )
    parser.add_argument(
        "--abort",
        action="store_true",
        help="With --demo, abort mid-utterance before finalization to verify zero committed output",
    )
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")
    args = parser.parse_args(argv)

    if args.abort and not args.demo:
        parser.error("--abort can only be used with --demo")

    if args.capabilities:
        report = run_capabilities_mode()
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            _print_capabilities(report)
        return 0

    if args.demo:
        if not args.json:
            print("Running synthetic bilingual (zh-en) streaming demo (zero editor dependency)...")
        report = run_demo_mode(abort=args.abort, quiet=args.json)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(f"Committed text: {report['confirmed_text']!r} (status={report['outcome_status']}, releases={report['release_calls']})")
        return 0

    try:
        report = run_wav_mode(args.wav)
    except (InvalidAudioError, ValueError, OSError, EOFError, wave.Error) as error:
        message = str(error) or "Invalid WAV input"
        if args.json:
            print(json.dumps({"mode": "wav", "error": message}, ensure_ascii=False))
        else:
            print(f"error: {message}", file=sys.stderr)
        return 2
    except ImportError as error:
        message = f"Speech recognizer dependency unavailable: {error}"
        if args.json:
            print(json.dumps({"mode": "wav", "error": message}, ensure_ascii=False))
        else:
            print(f"error: {message}", file=sys.stderr)
        return 2
    except RuntimeError as error:
        message = f"Speech recognizer failed: {error}"
        if args.json:
            print(json.dumps({"mode": "wav", "error": message}, ensure_ascii=False))
        else:
            print(f"error: {message}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(report["text"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
