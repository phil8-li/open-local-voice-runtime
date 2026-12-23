#!/usr/bin/env python3
"""Unified cross-runtime event replay & parity verifier (Python <-> TypeScript).

Generates (or reads via --pcm) a deterministic 16 kHz mono 16-bit PCM audio track split
across odd-byte half-sample boundaries (default 319 / 321 bytes), drives Python
DecodeSession to produce NDJSON wire events for both `stop()` and `abort()` scenarios
(with injected adversarial race/fault wire events), feeds the EXACT SAME NDJSON wire
stream into:
  1. Python `local_voice.replay_voice_stream_events(...)`
  2. TypeScript `replayVoiceStreamEvents(...)` via `node examples/replay_parity.mjs`
and verifies exact deep equality between both runtimes (including under `python3 -O`).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from types import SimpleNamespace
from typing import Any, Sequence
import wave

EXAMPLES_DIR = Path(__file__).resolve().parent
REPO_ROOT = EXAMPLES_DIR.parent
if str(REPO_ROOT) not in sys.path and (REPO_ROOT / "local_voice.py").is_file():
    sys.path.insert(0, str(REPO_ROOT))

from local_voice import (  # noqa: E402
    CHANNELS,
    DecodeSession,
    SAMPLE_RATE,
    SAMPLE_WIDTH,
    probe_capabilities,
    replay_voice_stream_events,
)

EXPECTED_INTERIM_REV1 = "打开 open local..."
EXPECTED_INTERIM_REV2 = "打开 Open Local Voice Runtime 测试 Kubernetes"
EXPECTED_FINAL_REV3 = "打开 Open Local Voice Runtime 测试 Kubernetes 部署"
DEFAULT_HOTWORDS = ("Open Local Voice Runtime", "Kubernetes")
STOP_RECORDING_ID = "rec-parity-stop-1"
ABORT_RECORDING_ID = "rec-parity-abort-1"
STALE_RECORDING_ID = "rec-stale-previous-0"

# 1.2 s of 16 kHz mono 16-bit PCM = 19,200 samples = 38,400 bytes = 60 x (319 + 321) bytes.
DEFAULT_TRACK_DURATION_SECONDS = 1.2
DEFAULT_TRACK_SAMPLES = int(SAMPLE_RATE * DEFAULT_TRACK_DURATION_SECONDS)
DEFAULT_TRACK_BYTES = DEFAULT_TRACK_SAMPLES * SAMPLE_WIDTH
# Minimum PCM length needed to demonstrate 3-phase odd-byte half-sample streaming (6 samples).
MIN_TRACK_BYTES = 12


def _require(condition: bool, message: str) -> None:
    """Enforce runtime invariants even when Python runs with -O optimization."""
    if not condition:
        raise RuntimeError(message)


def generate_deterministic_pcm(sample_count: int = DEFAULT_TRACK_SAMPLES) -> bytes:
    """Synthesize a deterministic 16 kHz mono signed 16-bit LE PCM audio track."""
    samples = bytearray(sample_count * SAMPLE_WIDTH)
    for i in range(sample_count):
        t = i / SAMPLE_RATE
        # Deterministic speech-band two-tone envelope (no external audio required).
        envelope = 0.5 * (1.0 - math.cos(2.0 * math.pi * i / max(1, sample_count - 1)))
        carrier = 0.65 * math.sin(2.0 * math.pi * 240.0 * t) + 0.35 * math.sin(2.0 * math.pi * 620.0 * t)
        value = max(-32767, min(32767, int(round(12000.0 * envelope * carrier))))
        struct.pack_into("<h", samples, i * SAMPLE_WIDTH, value)
    return bytes(samples)


def load_pcm_input(path: Path) -> bytes:
    """Read either a 16 kHz mono 16-bit PCM WAV file or raw 16-bit LE PCM bytes."""
    if path.suffix.lower() == ".wav":
        with wave.open(str(path), "rb") as wav_file:
            if (
                wav_file.getnchannels() != CHANNELS
                or wav_file.getsampwidth() != SAMPLE_WIDTH
                or wav_file.getframerate() != SAMPLE_RATE
            ):
                raise ValueError("Expected mono 16 kHz 16-bit PCM WAV input")
            pcm = wav_file.readframes(wav_file.getnframes())
    else:
        pcm = path.read_bytes()
    if not pcm or len(pcm) % SAMPLE_WIDTH != 0:
        raise ValueError("PCM input must be non-empty with an even byte length")
    if len(pcm) < MIN_TRACK_BYTES:
        raise ValueError(
            f"PCM input is too short ({len(pcm)} bytes); expected at least {MIN_TRACK_BYTES} bytes "
            f"({MIN_TRACK_BYTES // SAMPLE_WIDTH} samples) for 3-phase odd-byte streaming"
        )
    return pcm


def choose_odd_chunk_pattern(total_bytes: int) -> tuple[int, int]:
    """Use (319, 321) on standard tracks, or adapt to a smaller odd pair for short WAVs."""
    if total_bytes >= 2560:
        return (319, 321)
    # Target ~8-10 chunks while preserving odd chunk sizes (base_even - 1, base_even + 1).
    base_even = max(4, (total_bytes // 10) & ~1)
    return (base_even - 1, base_even + 1)


def split_odd_half_sample_chunks(
    pcm: bytes, pattern: Sequence[int] | None = None
) -> list[bytes]:
    """Split PCM into odd-byte chunks so 16-bit samples straddle chunk boundaries."""
    active_pattern = choose_odd_chunk_pattern(len(pcm)) if pattern is None else pattern
    chunks: list[bytes] = []
    offset = 0
    step_idx = 0
    total = len(pcm)
    while offset < total:
        size = active_pattern[step_idx % len(active_pattern)]
        chunks.append(pcm[offset : offset + size])
        offset += size
        step_idx += 1
    return chunks


def _plan_chunk_batches(pcm: bytes) -> tuple[list[bytes], int, int, int, int]:
    """Partition odd-byte chunks into 3 non-empty batches and compute exact even-byte thresholds."""
    if len(pcm) < MIN_TRACK_BYTES or len(pcm) % SAMPLE_WIDTH != 0:
        raise ValueError(
            f"PCM input must be an even length of at least {MIN_TRACK_BYTES} bytes (got {len(pcm)})"
        )
    chunks = split_odd_half_sample_chunks(pcm)
    _require(len(chunks) >= 3, f"Expected at least 3 chunks for 3-phase streaming, got {len(chunks)}")

    split_1 = max(1, len(chunks) // 3)
    # Keep split_1 odd when possible so phase 1 drains with an active 1-byte half-sample carry.
    if split_1 % 2 == 0 and split_1 > 1:
        split_1 -= 1
    split_2 = max(split_1 + 1, (len(chunks) * 3) // 4)
    if split_2 >= len(chunks):
        split_2 = len(chunks) - 1
    _require(0 < split_1 < split_2 < len(chunks), "Failed to plan 3 non-empty streaming batches")

    batch1_raw = sum(len(c) for c in chunks[:split_1])
    batch2_raw = sum(len(c) for c in chunks[:split_2])
    # DecodeSession processes complete 16-bit samples (floor to even byte count) on each drain.
    phase1_bytes = batch1_raw - (batch1_raw % SAMPLE_WIDTH)
    phase2_bytes = batch2_raw - (batch2_raw % SAMPLE_WIDTH)
    _require(
        0 < phase1_bytes < phase2_bytes < len(pcm),
        f"Invalid streaming phase thresholds ({phase1_bytes}, {phase2_bytes}, {len(pcm)})",
    )
    return chunks, split_1, split_2, phase1_bytes, phase2_bytes


class SyntheticBilingualRecognizer:
    """Deterministic bilingual zh-en recognizer with hotwords and word timestamps.

    Explicitly synthetic: models interim revision progression, proper-noun biasing
    after hotwords are configured, and finalization on end_utt() so parity tests run
    deterministically without external models or real user recordings.
    """

    provider = "synthetic-bilingual-zh-en"

    def __init__(self, phase1_bytes: int, phase2_bytes: int) -> None:
        self._phase1_bytes = max(SAMPLE_WIDTH, phase1_bytes)
        self._phase2_bytes = max(self._phase1_bytes + SAMPLE_WIDTH, phase2_bytes)
        self._hotwords: list[str] = []
        self._received = bytearray()
        self._ended = False
        self.start_calls = 0
        self.end_calls = 0
        self.process_calls = 0
        self.odd_chunk_lengths_seen = 0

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
        self._hotwords = [word for word in hotwords if isinstance(word, str) and word.strip()]
        return True

    def start_utt(self) -> None:
        self.start_calls += 1
        self._received.clear()
        self._ended = False

    def process_raw(self, data: bytes, no_search: bool, full_utt: bool) -> None:
        del no_search, full_utt
        self.process_calls += 1
        if len(data) % SAMPLE_WIDTH != 0:
            self.odd_chunk_lengths_seen += 1
        self._received.extend(data)

    def end_utt(self) -> None:
        self.end_calls += 1
        self._ended = True

    def _has_required_hotwords(self) -> bool:
        configured = set(self._hotwords)
        return "Open Local Voice Runtime" in configured and "Kubernetes" in configured

    def partial_hyp(self) -> SimpleNamespace | None:
        seen = len(self._received)
        if seen < self._phase1_bytes:
            return None
        if seen < self._phase2_bytes:
            return SimpleNamespace(hypstr=EXPECTED_INTERIM_REV1)
        if self._has_required_hotwords():
            return SimpleNamespace(hypstr=EXPECTED_INTERIM_REV2)
        return SimpleNamespace(hypstr="打开 open local voice runtime 测试 k8s")

    def hyp(self) -> SimpleNamespace | None:
        if not self._ended:
            return self.partial_hyp()
        if not self._received:
            return None
        if self._has_required_hotwords():
            return SimpleNamespace(hypstr=EXPECTED_FINAL_REV3)
        return SimpleNamespace(hypstr="打开 open local voice runtime 测试 k8s 部署")

    def hyp_timestamps(self) -> dict[str, object]:
        if self._ended:
            return {
                "startMs": 0,
                "endMs": 1200,
                "words": [
                    {"word": "打开", "startMs": 0, "endMs": 140},
                    {"word": "Open", "startMs": 150, "endMs": 240},
                    {"word": "Local", "startMs": 240, "endMs": 340},
                    {"word": "Voice", "startMs": 340, "endMs": 440},
                    {"word": "Runtime", "startMs": 440, "endMs": 560},
                    {"word": "测试", "startMs": 580, "endMs": 700},
                    {"word": "Kubernetes", "startMs": 720, "endMs": 960},
                    {"word": "部署", "startMs": 980, "endMs": 1200},
                ],
            }
        if len(self._received) < self._phase2_bytes:
            return {
                "startMs": 0,
                "endMs": 400,
                "words": [
                    {"word": "打开", "startMs": 0, "endMs": 140},
                    {"word": "open", "startMs": 150, "endMs": 260},
                    {"word": "local", "startMs": 270, "endMs": 400},
                ],
            }
        return {
            "startMs": 0,
            "endMs": 900,
            "words": [
                {"word": "打开", "startMs": 0, "endMs": 140},
                {"word": "Open", "startMs": 150, "endMs": 240},
                {"word": "Local", "startMs": 240, "endMs": 340},
                {"word": "Voice", "startMs": 340, "endMs": 440},
                {"word": "Runtime", "startMs": 440, "endMs": 560},
                {"word": "测试", "startMs": 580, "endMs": 700},
                {"word": "Kubernetes", "startMs": 720, "endMs": 900},
            ],
        }

    @property
    def received_bytes(self) -> bytes:
        return bytes(self._received)


def _feed_and_drain(session: DecodeSession, chunks: Sequence[bytes]) -> None:
    for chunk in chunks:
        while not session.feed(chunk):
            session.drain()
    session.drain()


def produce_stop_wire_stream(pcm: bytes, *, recording_id: str = STOP_RECORDING_ID) -> dict[str, Any]:
    """Run DecodeSession through split odd-byte PCM chunks -> stop(), plus adversarial wire events."""
    chunks, split_1, split_2, phase1_bytes, phase2_bytes = _plan_chunk_batches(pcm)

    recognizer = SyntheticBilingualRecognizer(phase1_bytes, phase2_bytes)
    emitted: list[dict[str, object]] = []
    release_count = 0

    def on_release() -> None:
        nonlocal release_count
        release_count += 1

    session = DecodeSession(
        recognizer,
        recording_id=recording_id,
        segment_id="seg-0",
        detected_language="zh-en",
        on_event=emitted.append,
        on_release=on_release,
        emit_interim=True,
        hotwords=DEFAULT_HOTWORDS,
    )
    _feed_and_drain(session, chunks[:split_1])
    _feed_and_drain(session, chunks[split_1:split_2])
    _feed_and_drain(session, chunks[split_2:])
    outcome = session.stop()

    _require(outcome.status == "completed", f"Unexpected stop outcome: {outcome}")
    _require(release_count == 1, f"Expected 1 release callback, got {release_count}")
    _require(recognizer.end_calls == 1, f"Expected 1 end_utt call, got {recognizer.end_calls}")
    _require(recognizer.odd_chunk_lengths_seen == 0, "Recognizer received an odd-length PCM buffer")
    _require(
        recognizer.received_bytes == pcm,
        "Half-sample carryover did not reconstruct exact PCM bytes",
    )

    # Emitted sequence is [ready, interim(rev 1), interim(rev 2), final(rev 3), end].
    _require(
        len(emitted) == 5
        and emitted[0].get("type") == "ready"
        and emitted[1].get("isFinal") is False
        and emitted[2].get("isFinal") is False
        and emitted[3].get("isFinal") is True
        and emitted[4].get("type") == "end",
        f"Unexpected DecodeSession event sequence: {emitted}",
    )

    ready_ev, interim1_ev, interim2_ev, final_ev, end_ev = emitted

    # Inject stale recordingId and out-of-order lower revision BEFORE final(rev 3) while the
    # segment is still OPEN (exercising open-segment monotonic revision rejection), then inject
    # a duplicate final right after final(rev 3) and a late transcript after end.
    adversarial_while_open: list[dict[str, object]] = [
        {
            "type": "transcript",
            "recordingId": STALE_RECORDING_ID,
            "segmentId": "seg-0",
            "revision": 99,
            "text": "stale final from previous recording",
            "isFinal": True,
        },
        {
            "type": "transcript",
            "recordingId": recording_id,
            "segmentId": "seg-0",
            "revision": 1,
            "text": "out-of-order lower revision while segment open",
            "isFinal": False,
        },
    ]
    adversarial_after_final: list[dict[str, object]] = [
        {
            "type": "transcript",
            "recordingId": recording_id,
            "segmentId": "seg-0",
            "revision": 4,
            "text": "duplicate final overwrite attempt",
            "isFinal": True,
        },
    ]
    adversarial_post_end: list[dict[str, object]] = [
        {
            "type": "transcript",
            "recordingId": recording_id,
            "segmentId": "seg-late",
            "revision": 1,
            "text": "late transcript after end",
            "isFinal": True,
        },
    ]

    wire_events = [
        ready_ev,
        interim1_ev,
        interim2_ev,
        *adversarial_while_open,
        final_ev,
        *adversarial_after_final,
        end_ev,
        *adversarial_post_end,
    ]
    ndjson_lines = [json.dumps(ev, ensure_ascii=False) for ev in wire_events]
    return {
        "recording_id": recording_id,
        "chunk_count": len(chunks),
        "odd_chunk_count": sum(1 for c in chunks if len(c) % SAMPLE_WIDTH != 0),
        "pcm_bytes": len(pcm),
        "pcm_sha256": hashlib.sha256(pcm).hexdigest(),
        "capabilities": probe_capabilities(recognizer).to_dict(),
        "ndjson_lines": ndjson_lines,
    }


def produce_abort_wire_stream(pcm: bytes, *, recording_id: str = ABORT_RECORDING_ID) -> dict[str, Any]:
    """Run DecodeSession on the same PCM track, abort() before final, and inject a racing late final."""
    chunks, split_1, split_2, phase1_bytes, phase2_bytes = _plan_chunk_batches(pcm)

    recognizer = SyntheticBilingualRecognizer(phase1_bytes, phase2_bytes)
    emitted: list[dict[str, object]] = []
    release_count = 0

    def on_release() -> None:
        nonlocal release_count
        release_count += 1

    session = DecodeSession(
        recognizer,
        recording_id=recording_id,
        segment_id="seg-0",
        detected_language="zh-en",
        on_event=emitted.append,
        on_release=on_release,
        emit_interim=True,
        hotwords=DEFAULT_HOTWORDS,
    )
    _feed_and_drain(session, chunks[:split_1])
    _feed_and_drain(session, chunks[split_1:split_2])
    outcome = session.abort("user-aborted")

    _require(outcome.status == "cancelled", f"Unexpected abort outcome: {outcome}")
    _require(outcome.text == "", f"Aborted session must return empty text, got {outcome.text!r}")
    _require(release_count == 1, f"Expected 1 release callback, got {release_count}")
    _require(recognizer.end_calls == 1, f"Expected 1 end_utt call, got {recognizer.end_calls}")
    _require(recognizer.odd_chunk_lengths_seen == 0, "Recognizer received an odd-length PCM buffer")

    # Inject a racing late final and a racing end event after abort.
    racing_late_events: list[dict[str, object]] = [
        {
            "type": "transcript",
            "recordingId": recording_id,
            "segmentId": "seg-0",
            "revision": 3,
            "text": EXPECTED_FINAL_REV3,
            "isFinal": True,
        },
        {"type": "end", "recordingId": recording_id},
    ]
    wire_events = [*emitted, *racing_late_events]
    ndjson_lines = [json.dumps(ev, ensure_ascii=False) for ev in wire_events]
    return {
        "recording_id": recording_id,
        "chunk_count": len(chunks),
        "pcm_bytes": len(pcm),
        "pcm_sha256": hashlib.sha256(pcm).hexdigest(),
        "ndjson_lines": ndjson_lines,
    }


def run_node_replay(
    ndjson_lines: Sequence[str],
    *,
    recording_id: str | None = None,
    abort_after_event_index: int | None = None,
    node_bin: str | None = None,
) -> dict[str, object]:
    """Invoke examples/replay_parity.mjs on the exact same NDJSON wire lines."""
    resolved_node = node_bin or shutil.which("node")
    if not resolved_node:
        raise RuntimeError("Node.js runtime not found on PATH (pass --node or activate Node 24+)")

    cmd = [resolved_node, str(EXAMPLES_DIR / "replay_parity.mjs")]
    if recording_id is not None:
        cmd.extend(["--recording-id", recording_id])
    if abort_after_event_index is not None:
        cmd.extend(["--abort-after", str(abort_after_event_index)])

    payload = "\n".join(ndjson_lines) + "\n"
    proc = subprocess.run(
        cmd,
        input=payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Node replay failed (exit {proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}"
        )
    return json.loads(proc.stdout)


def verify_cross_runtime_parity(
    pcm: bytes | None = None,
    *,
    sample_origin: str | None = None,
    node_bin: str | None = None,
) -> dict[str, Any]:
    """Execute stop, abort, and consumer-cancel replays across Python and TypeScript and assert exact parity."""
    if pcm is None:
        track = generate_deterministic_pcm()
        audio_origin = sample_origin or "synthetic"
    else:
        track = pcm
        audio_origin = sample_origin or "user_supplied"

    stop_trace = produce_stop_wire_stream(track)
    abort_trace = produce_abort_wire_stream(track)

    py_stop = replay_voice_stream_events(
        stop_trace["ndjson_lines"], recording_id=stop_trace["recording_id"]
    )
    ts_stop = run_node_replay(
        stop_trace["ndjson_lines"],
        recording_id=stop_trace["recording_id"],
        node_bin=node_bin,
    )

    py_abort = replay_voice_stream_events(
        abort_trace["ndjson_lines"], recording_id=abort_trace["recording_id"]
    )
    ts_abort = run_node_replay(
        abort_trace["ndjson_lines"],
        recording_id=abort_trace["recording_id"],
        node_bin=node_bin,
    )

    # Consumer-driven abort right after interim rev 2 (index 2), BEFORE rev 3 final arrives.
    py_cancel_mid = replay_voice_stream_events(
        stop_trace["ndjson_lines"],
        recording_id=stop_trace["recording_id"],
        abort_after_event_index=2,
    )
    ts_cancel_mid = run_node_replay(
        stop_trace["ndjson_lines"],
        recording_id=stop_trace["recording_id"],
        abort_after_event_index=2,
        node_bin=node_bin,
    )

    checks = {
        "stop_exact_parity": py_stop == ts_stop,
        "abort_exact_parity": py_abort == ts_abort,
        "cancel_after_index_exact_parity": py_cancel_mid == ts_cancel_mid,
        "stop_interims_and_proper_noun_correction": (
            [item["text"] for item in py_stop["interimHistory"]]
            == [EXPECTED_INTERIM_REV1, EXPECTED_INTERIM_REV2]
        ),
        "stop_single_confirmed_final": (
            len(py_stop["confirmedSegments"]) == 1
            and py_stop["confirmedText"] == EXPECTED_FINAL_REV3
            and py_stop["status"] == "end"
        ),
        "stop_adversarial_events_rejected": (
            py_stop["rejectedCounts"]["recording-mismatch"] == 1
            and py_stop["rejectedCounts"]["stale-or-duplicate"] == 2
            and py_stop["rejectedCounts"]["terminal"] == 1
        ),
        "abort_zero_confirmed_text": (
            py_abort["status"] == "error"
            and py_abort["confirmedText"] == ""
            and py_abort["confirmedSegments"] == []
            and py_abort["rejectedCounts"]["terminal"] == 2
        ),
        "cancel_after_index_zero_confirmed_text": (
            py_cancel_mid["status"] == "cancelled"
            and py_cancel_mid["confirmedText"] == ""
            and py_cancel_mid["confirmedSegments"] == []
            and py_cancel_mid["rejectedCounts"]["terminal"] == 6
        ),
    }

    return {
        "sample_origin": audio_origin,
        "recognizer_origin": "synthetic",
        "pcm": {
            "sample_rate_hz": SAMPLE_RATE,
            "channels": CHANNELS,
            "sample_width_bytes": SAMPLE_WIDTH,
            "total_bytes": len(track),
            "sha256": stop_trace["pcm_sha256"],
            "chunk_count": stop_trace["chunk_count"],
            "odd_byte_chunks": stop_trace["odd_chunk_count"],
        },
        "parity_ok": all(checks.values()),
        "checks": checks,
        "scenarios": {
            "stop": {
                "wire_event_count": len(stop_trace["ndjson_lines"]),
                "python": py_stop,
                "typescript": ts_stop,
            },
            "abort": {
                "wire_event_count": len(abort_trace["ndjson_lines"]),
                "python": py_abort,
                "typescript": ts_abort,
            },
            "cancel_after_index": {
                "abort_after_event_index": 2,
                "wire_event_count": len(stop_trace["ndjson_lines"]),
                "python": py_cancel_mid,
                "typescript": ts_cancel_mid,
            },
        },
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pcm",
        type=Path,
        help=f"Optional 16 kHz mono 16-bit PCM or WAV file (min {MIN_TRACK_BYTES} bytes)",
    )
    parser.add_argument("--node", dest="node_bin", help="Path to Node.js >=24 binary")
    parser.add_argument(
        "--emit-ndjson",
        choices=("stop", "abort"),
        help="Emit only the raw NDJSON wire stream for piping into replay_parity.mjs or headless_stream",
    )
    parser.add_argument("--json", action="store_true", help="Print full structured JSON report")
    args = parser.parse_args(argv)

    try:
        if args.pcm is not None:
            pcm = load_pcm_input(args.pcm)
            audio_origin = "user_supplied"
        else:
            pcm = generate_deterministic_pcm()
            audio_origin = "synthetic"
    except (ValueError, OSError, EOFError, wave.Error) as error:
        if args.json:
            print(json.dumps({"parity_ok": False, "error": str(error)}, ensure_ascii=False))
        else:
            print(f"error: {error}", file=sys.stderr)
        return 2

    try:
        if args.emit_ndjson is not None:
            trace = (
                produce_stop_wire_stream(pcm)
                if args.emit_ndjson == "stop"
                else produce_abort_wire_stream(pcm)
            )
            for line in trace["ndjson_lines"]:
                print(line)
            return 0

        report = verify_cross_runtime_parity(
            pcm, sample_origin=audio_origin, node_bin=args.node_bin
        )
    except Exception as error:
        if args.json:
            print(json.dumps({"parity_ok": False, "error": str(error)}, ensure_ascii=False))
        else:
            print(f"error: {error}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        pcm_info = report["pcm"]
        print(
            f"PCM track ({report['sample_origin']} audio, {report['recognizer_origin']} recognizer): "
            f"{pcm_info['total_bytes']} bytes (16 kHz mono s16le, {pcm_info['chunk_count']} chunks, "
            f"{pcm_info['odd_byte_chunks']} odd-byte splits, sha256={pcm_info['sha256'][:12]}...)"
        )
        stop_py = report["scenarios"]["stop"]["python"]
        abort_py = report["scenarios"]["abort"]["python"]
        print(f"Stop interims:  {[ev['text'] for ev in stop_py['interimHistory']]}")
        print(f"Stop confirmed: {stop_py['confirmedText']!r} (rejections={stop_py['rejectedCounts']})")
        print(
            f"Abort confirmed: {abort_py['confirmedText']!r} "
            f"(status={abort_py['status']}, rejections={abort_py['rejectedCounts']})"
        )
        print(f"Cross-runtime parity (Python == TypeScript): {'PASS' if report['parity_ok'] else 'FAIL'}")

    return 0 if report["parity_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
