#!/usr/bin/env python3
"""Runnable Python fault & recovery examples for open-local-voice-runtime.

Scenarios (--scenario disconnect|no-device|permission-denied|all):
  1. disconnect: mid-stream PCM truncation (odd trailing byte) -> InvalidAudioError,
     single end_utt + on_release, zero partial text committed, clean fresh-session recovery.
  2. no-device: host capture probe finds zero input devices -> explicit "unsupported"
     error and unavailable device capability, zero leaked sessions, no network fallback.
  3. permission-denied: mid-stream OS mic permission revocation -> immediate single
     device release, buffered interim purged, late racing final rejected, zero commit.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path and (REPO_ROOT / "local_voice.py").is_file():
    sys.path.insert(0, str(REPO_ROOT))

from local_voice import (  # noqa: E402
    CapabilityDetail,
    DecodeSession,
    InvalidAudioError,
    SessionOutcome,
    probe_capabilities,
    replay_voice_stream_events,
)


class _FaultDemoRecognizer:
    """Deterministic local recognizer tracking exact lifecycle calls."""

    provider = "synthetic-local-fault-demo"

    def __init__(self, *, interim_text: str, final_text: str) -> None:
        self._interim_text = interim_text
        self._final_text = final_text
        self._received = bytearray()
        self._ended = False
        self.start_calls = 0
        self.end_calls = 0

    def capabilities(self) -> dict[str, object]:
        return {
            "provider": self.provider,
            "languages": {"en": {"status": "available"}, "zh-en": {"status": "available"}},
            "hotwords": {"status": "unavailable", "reason": "Not needed in fault demo"},
            "timestamps": {"status": "unavailable", "reason": "Not needed in fault demo"},
        }

    def start_utt(self) -> None:
        self.start_calls += 1
        self._received.clear()
        self._ended = False

    def process_raw(self, data: bytes, no_search: bool, full_utt: bool) -> None:
        del no_search, full_utt
        self._received.extend(data)

    def end_utt(self) -> None:
        self.end_calls += 1
        self._ended = True

    def partial_hyp(self) -> SimpleNamespace | None:
        return SimpleNamespace(hypstr=self._interim_text) if self._received else None

    def hyp(self) -> SimpleNamespace | None:
        if not self._received:
            return None
        return SimpleNamespace(hypstr=self._final_text if self._ended else self._interim_text)


def _even_pcm(sample_count: int = 320) -> bytes:
    return b"\x01\x02" * sample_count


def run_disconnect_scenario() -> dict[str, Any]:
    """Scenario 1: Mid-stream PCM truncation leaves odd trailing byte, then recovers cleanly."""
    recording_id = "rec-fault-disconnect-1"
    recognizer = _FaultDemoRecognizer(
        interim_text="打开 Open Local...",
        final_text="SHOULD NEVER COMMIT ON DISCONNECT",
    )
    events: list[dict[str, object]] = []
    callback_order: list[str] = []
    terminal_outcomes: list[SessionOutcome] = []

    def on_release() -> None:
        callback_order.append("release")

    def on_terminal(outcome: SessionOutcome) -> None:
        callback_order.append("terminal")
        terminal_outcomes.append(outcome)

    session = DecodeSession(
        recognizer,
        recording_id=recording_id,
        on_event=events.append,
        on_release=on_release,
        on_terminal=on_terminal,
    )
    session.feed(_even_pcm(320))
    session.drain()
    # Stream disconnects mid-sample, leaving an odd trailing byte (319 bytes).
    session.feed(b"\x03" * 319)

    raised_error_type: str | None = None
    raised_error_message: str | None = None
    try:
        session.stop()
    except InvalidAudioError as error:
        raised_error_type = type(error).__name__
        raised_error_message = str(error)

    # Even if a late final arrives on the wire after disconnect, replay rejects it.
    wire_with_late_final = [
        *events,
        {
            "type": "transcript",
            "recordingId": recording_id,
            "segmentId": "seg-0",
            "revision": 2,
            "text": "late racing final after disconnect",
            "isFinal": True,
        },
    ]
    replay = replay_voice_stream_events(wire_with_late_final, recording_id=recording_id)

    # Recovery: discard failed session/recognizer and start a fresh recording.
    recovery_recording_id = "rec-fault-disconnect-recovery-2"
    recovery_recognizer = _FaultDemoRecognizer(
        interim_text="恢复录音中...",
        final_text="恢复录音成功 Open Local Voice Runtime",
    )
    recovery_events: list[dict[str, object]] = []
    recovery_releases = 0

    def on_recovery_release() -> None:
        nonlocal recovery_releases
        recovery_releases += 1

    recovery_session = DecodeSession(
        recovery_recognizer,
        recording_id=recovery_recording_id,
        on_event=recovery_events.append,
        on_release=on_recovery_release,
    )
    recovery_session.feed(_even_pcm(320))
    recovery_session.drain()
    recovery_session.feed(_even_pcm(320))
    recovery_outcome = recovery_session.stop()
    recovery_replay = replay_voice_stream_events(recovery_events, recording_id=recovery_recording_id)

    passed = (
        raised_error_type == "InvalidAudioError"
        and recognizer.end_calls == 1
        and callback_order == ["release", "terminal"]
        and len(terminal_outcomes) == 1
        and terminal_outcomes[0].status == "error"
        and replay["status"] == "error"
        and replay["confirmedText"] == ""
        and replay["confirmedSegments"] == []
        and replay["rejectedCounts"]["terminal"] == 1
        and recovery_outcome.status == "completed"
        and recovery_releases == 1
        and recovery_replay["confirmedText"] == "恢复录音成功 Open Local Voice Runtime"
    )

    return {
        "scenario": "disconnect",
        "passed": passed,
        "raisedError": {"type": raised_error_type, "message": raised_error_message},
        "endUttCalls": recognizer.end_calls,
        "releaseCalls": callback_order.count("release"),
        "terminalCalls": callback_order.count("terminal"),
        "callbackOrder": callback_order,
        "interimSeen": [ev["text"] for ev in replay["interimHistory"]],
        "confirmedText": replay["confirmedText"],
        "confirmedSegments": replay["confirmedSegments"],
        "wireReplay": replay,
        "recovery": {
            "recordingId": recovery_recording_id,
            "status": recovery_outcome.status,
            "releaseCalls": recovery_releases,
            "confirmedText": recovery_replay["confirmedText"],
            "message": "Discard failed recognizer and start a fresh DecodeSession with a new recording_id.",
        },
    }


def run_no_device_scenario() -> dict[str, Any]:
    """Scenario 2: Host capture probe finds zero input devices -> explicit unsupported error."""
    recording_id = "rec-fault-no-device-1"
    available_input_devices: list[str] = []
    active_sessions = 0
    network_fallback = False

    recognizer = _FaultDemoRecognizer(
        interim_text="unused",
        final_text="unused",
    )
    device_capability = (
        CapabilityDetail("available")
        if available_input_devices
        else CapabilityDetail("unavailable", "No audio input device detected on host")
    )
    provider_caps = probe_capabilities(None)

    wire_events: list[dict[str, object]] = []
    if device_capability.status != "available":
        # Host fails closed before opening DecodeSession: zero leaked sessions, no network fallback.
        wire_events.append({"type": "error", "code": "unsupported", "recordingId": recording_id})

    replay = replay_voice_stream_events(wire_events, recording_id=recording_id)

    # Recovery: once a local input device is attached, re-probe and open a fresh session.
    available_input_devices.append("local-usb-mic-0")
    recovery_recording_id = "rec-fault-no-device-recovery-2"
    recovery_recognizer = _FaultDemoRecognizer(
        interim_text="麦克风已就绪...",
        final_text="麦克风已就绪 local capture active",
    )
    recovery_events: list[dict[str, object]] = []
    active_sessions += 1
    try:
        recovery_session = DecodeSession(
            recovery_recognizer,
            recording_id=recovery_recording_id,
            on_event=recovery_events.append,
        )
        recovery_session.feed(_even_pcm(320))
        recovery_session.drain()
        recovery_outcome = recovery_session.stop()
    finally:
        active_sessions -= 1
    recovery_replay = replay_voice_stream_events(recovery_events, recording_id=recovery_recording_id)

    passed = (
        device_capability.status == "unavailable"
        and recognizer.start_calls == 0
        and active_sessions == 0
        and network_fallback is False
        and wire_events == [{"type": "error", "code": "unsupported", "recordingId": recording_id}]
        and replay["status"] == "error"
        and replay["confirmedText"] == ""
        and replay["confirmedSegments"] == []
        and recovery_outcome.status == "completed"
        and recovery_replay["confirmedText"] == "麦克风已就绪 local capture active"
    )

    return {
        "scenario": "no-device",
        "passed": passed,
        "deviceCapability": device_capability.to_dict(),
        "defaultProviderCapabilities": provider_caps.to_dict(),
        "recognizerStartCalls": recognizer.start_calls,
        "activeSessions": active_sessions,
        "networkFallback": network_fallback,
        "errorCode": "unsupported",
        "confirmedText": replay["confirmedText"],
        "confirmedSegments": replay["confirmedSegments"],
        "wireReplay": replay,
        "recovery": {
            "recordingId": recovery_recording_id,
            "detectedDevices": available_input_devices,
            "status": recovery_outcome.status,
            "confirmedText": recovery_replay["confirmedText"],
            "message": "Connect or enable a local microphone and re-probe devices; never fall back to network ASR.",
        },
    }


def run_permission_denied_scenario() -> dict[str, Any]:
    """Scenario 3: Mid-stream OS mic permission revocation -> immediate release, zero commit."""
    recording_id = "rec-fault-perm-1"
    recognizer = _FaultDemoRecognizer(
        interim_text="打开 Open Local Voice Runtime",
        final_text="SHOULD NEVER COMMIT AFTER PERMISSION REVOKED",
    )
    events: list[dict[str, object]] = []
    callback_order: list[str] = []
    terminal_outcomes: list[SessionOutcome] = []

    def on_release() -> None:
        callback_order.append("release")

    def on_terminal(outcome: SessionOutcome) -> None:
        callback_order.append("terminal")
        terminal_outcomes.append(outcome)

    session = DecodeSession(
        recognizer,
        recording_id=recording_id,
        on_event=events.append,
        on_release=on_release,
        on_terminal=on_terminal,
    )
    session.feed(_even_pcm(320))
    session.drain()

    # Mid-stream OS microphone permission is revoked by user / OS privacy control.
    outcome = session.revoke("os-microphone-permission-denied")
    # Repeated revoke/cancel and late audio chunks are ignored with zero extra release calls.
    session.revoke("duplicate-revoke")
    late_feed_accepted = session.feed(_even_pcm(160))

    # Inject a racing late final on the wire after permission-denied error.
    wire_with_racing_final = [
        *events,
        {
            "type": "transcript",
            "recordingId": recording_id,
            "segmentId": "seg-0",
            "revision": 2,
            "text": "racing late final after permission-denied",
            "isFinal": True,
        },
        {"type": "end", "recordingId": recording_id},
    ]
    replay = replay_voice_stream_events(wire_with_racing_final, recording_id=recording_id)

    # Recovery: after user explicitly re-grants OS mic permission, start a fresh session.
    recovery_recording_id = "rec-fault-perm-recovery-2"
    recovery_recognizer = _FaultDemoRecognizer(
        interim_text="权限已恢复...",
        final_text="权限已恢复 local dictation resumed",
    )
    recovery_events: list[dict[str, object]] = []
    recovery_session = DecodeSession(
        recovery_recognizer,
        recording_id=recovery_recording_id,
        on_event=recovery_events.append,
    )
    recovery_session.feed(_even_pcm(320))
    recovery_session.drain()
    recovery_outcome = recovery_session.stop()
    recovery_replay = replay_voice_stream_events(recovery_events, recording_id=recovery_recording_id)

    emitted_error = next((ev for ev in events if ev.get("type") == "error"), None)
    passed = (
        outcome.status == "revoked"
        and outcome.text == ""
        and late_feed_accepted is False
        and session.stats()["ignored_chunks"] == 1
        and recognizer.end_calls == 1
        and callback_order == ["release", "terminal"]
        and emitted_error == {"type": "error", "code": "permission-denied", "recordingId": recording_id}
        and replay["status"] == "error"
        and replay["confirmedText"] == ""
        and replay["confirmedSegments"] == []
        and replay["rejectedCounts"]["terminal"] == 2
        and recovery_outcome.status == "completed"
        and recovery_replay["confirmedText"] == "权限已恢复 local dictation resumed"
    )

    return {
        "scenario": "permission-denied",
        "passed": passed,
        "outcomeStatus": outcome.status,
        "emittedError": emitted_error,
        "endUttCalls": recognizer.end_calls,
        "releaseCalls": callback_order.count("release"),
        "terminalCalls": callback_order.count("terminal"),
        "callbackOrder": callback_order,
        "lateFeedAccepted": late_feed_accepted,
        "sessionStats": session.stats(),
        "interimPurged": replay["confirmedText"] == "" and replay["confirmedSegments"] == [],
        "confirmedText": replay["confirmedText"],
        "confirmedSegments": replay["confirmedSegments"],
        "wireReplay": replay,
        "recovery": {
            "recordingId": recovery_recording_id,
            "status": recovery_outcome.status,
            "confirmedText": recovery_replay["confirmedText"],
            "message": "Prompt user to re-grant OS microphone permission, then open a new DecodeSession.",
        },
    }


SCENARIOS = {
    "disconnect": run_disconnect_scenario,
    "no-device": run_no_device_scenario,
    "permission-denied": run_permission_denied_scenario,
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scenario",
        choices=("disconnect", "no-device", "permission-denied", "all"),
        default="all",
        help="Fault scenario to run (default: all)",
    )
    parser.add_argument("--json", action="store_true", help="Emit structured JSON report")
    args = parser.parse_args(argv)

    selected = list(SCENARIOS) if args.scenario == "all" else [args.scenario]
    results = {name: SCENARIOS[name]() for name in selected}
    all_passed = all(item["passed"] for item in results.values())

    report = {
        "runtime": "python",
        "scenario": args.scenario,
        "allPassed": all_passed,
        "results": results,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for name, item in results.items():
            status = "PASS" if item["passed"] else "FAIL"
            print(
                f"[{status}] {name}: confirmed={item['confirmedText']!r}, "
                f"recovery={item['recovery']['status']} ({item['recovery']['confirmedText']!r})"
            )
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
