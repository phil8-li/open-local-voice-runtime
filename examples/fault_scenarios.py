#!/usr/bin/env python3
"""Runnable Python fault & recovery examples for open-local-voice-runtime.

Scenarios (--scenario disconnect|no-device|permission-denied|all):
  1. disconnect: covers BOTH (a) mid-stream PCM truncation leaving an odd trailing byte
     on stop() -> InvalidAudioError, AND (b) mid-stream transport/recognizer exception
     during drain() -> RuntimeError. Verifies single end_utt + on_release before
     on_terminal, pre-fault interim existed and was purged, zero partial text committed,
     and clean recovery on a fresh session.
  2. no-device: host capture probe finds zero input devices -> explicit "unsupported"
     error and unavailable device capability, zero sessions started or leaked in host
     registry, local offline capability contract only, and clean recovery once a local
     device is attached.
  3. permission-denied: mid-stream OS mic permission revocation -> immediate single
     device release before on_terminal, pre-revoke interim existed and was purged, late
     chunks & racing finals rejected, zero committed text, and clean recovery on re-grant.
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
    """Deterministic local recognizer tracking exact lifecycle calls and optional mid-stream fault."""

    provider = "synthetic-local-fault-demo"

    def __init__(
        self,
        *,
        interim_text: str,
        final_text: str,
        fail_on_process_call: int | None = None,
        fail_message: str = "Audio transport stream disconnected",
    ) -> None:
        self._interim_text = interim_text
        self._final_text = final_text
        self._fail_on_process_call = fail_on_process_call
        self._fail_message = fail_message
        self._received = bytearray()
        self._ended = False
        self.start_calls = 0
        self.end_calls = 0
        self.process_calls = 0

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
        self.process_calls += 1
        if self._fail_on_process_call is not None and self.process_calls == self._fail_on_process_call:
            raise RuntimeError(self._fail_message)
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


class _LiveInterimView:
    """Minimal single-stream live interim tracker updated from DecodeSession wire events."""

    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []
        self.active_interim: str = ""

    def __call__(self, event: dict[str, object]) -> None:
        self.events.append(event)
        kind = event.get("type")
        if kind == "transcript":
            if event.get("isFinal"):
                self.active_interim = ""
            else:
                self.active_interim = str(event.get("text", ""))
        elif kind in ("end", "error"):
            self.active_interim = ""


def _even_pcm(sample_count: int = 320) -> bytes:
    return b"\x01\x02" * sample_count


def run_disconnect_scenario() -> dict[str, Any]:
    """Scenario 1: Mid-stream odd-byte truncation AND mid-stream drain exception, then clean recovery."""
    # Sub-case A: Mid-stream truncation leaving an odd trailing PCM byte on stop().
    trunc_id = "rec-fault-disconnect-odd-1"
    trunc_recognizer = _FaultDemoRecognizer(
        interim_text="打开 Open Local...",
        final_text="SHOULD NEVER COMMIT ON TRUNCATED DISCONNECT",
    )
    trunc_view = _LiveInterimView()
    trunc_order: list[str] = []
    trunc_terminals: list[SessionOutcome] = []

    trunc_session = DecodeSession(
        trunc_recognizer,
        recording_id=trunc_id,
        on_event=trunc_view,
        on_release=lambda: trunc_order.append("release"),
        on_terminal=lambda outcome: (trunc_order.append("terminal"), trunc_terminals.append(outcome)),
    )
    trunc_session.feed(_even_pcm(320))
    trunc_session.drain()
    interim_before_trunc = trunc_view.active_interim
    # Stream drops mid-sample, leaving an odd trailing byte (319 bytes).
    trunc_session.feed(b"\x03" * 319)

    trunc_error_type: str | None = None
    trunc_error_message: str | None = None
    try:
        trunc_session.stop()
    except InvalidAudioError as error:
        trunc_error_type = type(error).__name__
        trunc_error_message = str(error)

    interim_after_trunc = trunc_view.active_interim
    trunc_wire = [
        *trunc_view.events,
        {
            "type": "transcript",
            "recordingId": trunc_id,
            "segmentId": "seg-0",
            "revision": 2,
            "text": "late racing final after odd-byte disconnect",
            "isFinal": True,
        },
    ]
    trunc_replay = replay_voice_stream_events(trunc_wire, recording_id=trunc_id)

    # Sub-case B: Mid-stream transport/recognizer exception during drain().
    drop_id = "rec-fault-disconnect-drop-2"
    drop_recognizer = _FaultDemoRecognizer(
        interim_text="打开 Kubernetes...",
        final_text="SHOULD NEVER COMMIT ON TRANSPORT DROP",
        fail_on_process_call=2,
        fail_message="Audio transport stream disconnected mid-utterance",
    )
    drop_view = _LiveInterimView()
    drop_order: list[str] = []
    drop_terminals: list[SessionOutcome] = []

    drop_session = DecodeSession(
        drop_recognizer,
        recording_id=drop_id,
        on_event=drop_view,
        on_release=lambda: drop_order.append("release"),
        on_terminal=lambda outcome: (drop_order.append("terminal"), drop_terminals.append(outcome)),
    )
    drop_session.feed(_even_pcm(320))
    drop_session.drain()
    interim_before_drop = drop_view.active_interim

    drop_error_type: str | None = None
    drop_error_message: str | None = None
    drop_session.feed(_even_pcm(320))
    try:
        drop_session.drain()
    except RuntimeError as error:
        drop_error_type = type(error).__name__
        drop_error_message = str(error)

    interim_after_drop = drop_view.active_interim
    late_drop_feed_accepted = drop_session.feed(_even_pcm(160))
    drop_wire = [
        *drop_view.events,
        {
            "type": "transcript",
            "recordingId": drop_id,
            "segmentId": "seg-0",
            "revision": 2,
            "text": "late racing final after transport drop",
            "isFinal": True,
        },
    ]
    drop_replay = replay_voice_stream_events(drop_wire, recording_id=drop_id)

    # Recovery: discard failed recognizers and start a fresh recording session.
    recovery_id = "rec-fault-disconnect-recovery-3"
    recovery_recognizer = _FaultDemoRecognizer(
        interim_text="恢复录音中...",
        final_text="恢复录音成功 Open Local Voice Runtime",
    )
    recovery_view = _LiveInterimView()
    recovery_releases = 0

    def on_recovery_release() -> None:
        nonlocal recovery_releases
        recovery_releases += 1

    recovery_session = DecodeSession(
        recovery_recognizer,
        recording_id=recovery_id,
        on_event=recovery_view,
        on_release=on_recovery_release,
    )
    recovery_session.feed(_even_pcm(320))
    recovery_session.drain()
    recovery_session.feed(_even_pcm(320))
    recovery_outcome = recovery_session.stop()
    recovery_replay = replay_voice_stream_events(recovery_view.events, recording_id=recovery_id)

    trunc_ok = (
        trunc_error_type == "InvalidAudioError"
        and interim_before_trunc == "打开 Open Local..."
        and interim_after_trunc == ""
        and trunc_recognizer.end_calls == 1
        and trunc_order == ["release", "terminal"]
        and len(trunc_terminals) == 1
        and trunc_terminals[0].status == "error"
        and trunc_replay["status"] == "error"
        and trunc_replay["confirmedText"] == ""
        and trunc_replay["confirmedSegments"] == []
        and trunc_replay["rejectedCounts"]["terminal"] == 1
    )
    drop_ok = (
        drop_error_type == "RuntimeError"
        and interim_before_drop == "打开 Kubernetes..."
        and interim_after_drop == ""
        and late_drop_feed_accepted is False
        and drop_recognizer.end_calls == 1
        and drop_order == ["release", "terminal"]
        and len(drop_terminals) == 1
        and drop_terminals[0].status == "error"
        and drop_replay["status"] == "error"
        and drop_replay["confirmedText"] == ""
        and drop_replay["confirmedSegments"] == []
        and drop_replay["rejectedCounts"]["terminal"] == 1
    )
    recovery_ok = (
        recovery_outcome.status == "completed"
        and recovery_releases == 1
        and recovery_recognizer.end_calls == 1
        and recovery_replay["confirmedText"] == "恢复录音成功 Open Local Voice Runtime"
    )

    return {
        "scenario": "disconnect",
        "passed": trunc_ok and drop_ok and recovery_ok,
        "raisedError": {"type": trunc_error_type, "message": trunc_error_message},
        "interimBeforeFault": interim_before_trunc,
        "interimAfterFault": interim_after_trunc,
        "endUttCalls": trunc_recognizer.end_calls,
        "releaseCalls": trunc_order.count("release"),
        "terminalCalls": trunc_order.count("terminal"),
        "callbackOrder": trunc_order,
        "confirmedText": trunc_replay["confirmedText"],
        "confirmedSegments": trunc_replay["confirmedSegments"],
        "wireReplay": trunc_replay,
        "midStreamException": {
            "passed": drop_ok,
            "raisedError": {"type": drop_error_type, "message": drop_error_message},
            "interimBeforeFault": interim_before_drop,
            "interimAfterFault": interim_after_drop,
            "endUttCalls": drop_recognizer.end_calls,
            "callbackOrder": drop_order,
            "lateFeedAccepted": late_drop_feed_accepted,
            "confirmedText": drop_replay["confirmedText"],
            "wireReplay": drop_replay,
        },
        "recovery": {
            "recordingId": recovery_id,
            "status": recovery_outcome.status,
            "releaseCalls": recovery_releases,
            "endUttCalls": recovery_recognizer.end_calls,
            "confirmedText": recovery_replay["confirmedText"],
            "message": "Discard failed recognizer and start a fresh DecodeSession with a new recording_id.",
        },
    }


def run_no_device_scenario() -> dict[str, Any]:
    """Scenario 2: Host capture probe finds zero input devices -> explicit unsupported error."""
    recording_id = "rec-fault-no-device-1"
    available_input_devices: list[str] = []
    active_sessions: dict[str, DecodeSession] = {}

    recognizer = _FaultDemoRecognizer(interim_text="unused", final_text="unused")
    device_capability = (
        CapabilityDetail("available")
        if available_input_devices
        else CapabilityDetail("unavailable", "No audio input device detected on host")
    )
    provider_caps = probe_capabilities(None)

    wire_events: list[dict[str, object]] = []
    if device_capability.status != "available":
        # Host fails closed before opening DecodeSession: zero leaked sessions, explicit unsupported code.
        wire_events.append({"type": "error", "code": "unsupported", "recordingId": recording_id})

    replay = replay_voice_stream_events(wire_events, recording_id=recording_id)
    emitted_error = next((ev for ev in wire_events if ev.get("type") == "error"), None)
    error_code = str(emitted_error["code"]) if emitted_error is not None else None

    # Recovery: once a local input device is attached, re-probe and open a fresh session in the registry.
    available_input_devices.append("local-usb-mic-0")
    recovery_id = "rec-fault-no-device-recovery-2"
    recovery_recognizer = _FaultDemoRecognizer(
        interim_text="麦克风已就绪...",
        final_text="麦克风已就绪 local capture active",
    )
    recovery_view = _LiveInterimView()
    recovery_releases = 0

    def on_recovery_release() -> None:
        nonlocal recovery_releases
        recovery_releases += 1
        active_sessions.pop(recovery_id, None)

    recovery_session = DecodeSession(
        recovery_recognizer,
        recording_id=recovery_id,
        on_event=recovery_view,
        on_release=on_recovery_release,
    )
    active_sessions[recovery_id] = recovery_session
    recovery_session.feed(_even_pcm(320))
    recovery_session.drain()
    recovery_outcome = recovery_session.stop()
    recovery_replay = replay_voice_stream_events(recovery_view.events, recording_id=recovery_id)

    passed = (
        device_capability.status == "unavailable"
        and bool(device_capability.reason)
        and provider_caps.provider == "pocketsphinx-en-us"
        and not provider_caps.supports_language("zh")
        and recognizer.start_calls == 0
        and len(active_sessions) == 0
        and error_code == "unsupported"
        and replay["status"] == "error"
        and replay["confirmedText"] == ""
        and replay["confirmedSegments"] == []
        and recovery_outcome.status == "completed"
        and recovery_releases == 1
        and recovery_recognizer.end_calls == 1
        and recovery_replay["confirmedText"] == "麦克风已就绪 local capture active"
    )

    return {
        "scenario": "no-device",
        "passed": passed,
        "deviceCapability": device_capability.to_dict(),
        "defaultProviderCapabilities": provider_caps.to_dict(),
        "recognizerStartCalls": recognizer.start_calls,
        "activeSessions": len(active_sessions),
        "errorCode": error_code,
        "confirmedText": replay["confirmedText"],
        "confirmedSegments": replay["confirmedSegments"],
        "wireReplay": replay,
        "recovery": {
            "recordingId": recovery_id,
            "detectedDevices": available_input_devices,
            "status": recovery_outcome.status,
            "releaseCalls": recovery_releases,
            "endUttCalls": recovery_recognizer.end_calls,
            "confirmedText": recovery_replay["confirmedText"],
            "message": "Connect or enable a local microphone and re-probe devices; never fall back to network ASR.",
        },
    }


def run_permission_denied_scenario() -> dict[str, Any]:
    """Scenario 3: Mid-stream OS mic permission revocation -> immediate release, purged interim, zero commit."""
    recording_id = "rec-fault-perm-1"
    recognizer = _FaultDemoRecognizer(
        interim_text="打开 Open Local Voice Runtime",
        final_text="SHOULD NEVER COMMIT AFTER PERMISSION REVOKED",
    )
    view = _LiveInterimView()
    callback_order: list[str] = []
    terminal_outcomes: list[SessionOutcome] = []

    session = DecodeSession(
        recognizer,
        recording_id=recording_id,
        on_event=view,
        on_release=lambda: callback_order.append("release"),
        on_terminal=lambda outcome: (callback_order.append("terminal"), terminal_outcomes.append(outcome)),
    )
    session.feed(_even_pcm(320))
    session.drain()
    interim_before_revoke = view.active_interim

    # Mid-stream OS microphone permission is revoked by user / OS privacy control.
    outcome = session.revoke("os-microphone-permission-denied")
    # Repeated revoke and late audio chunks are ignored with zero extra release calls.
    session.revoke("duplicate-revoke")
    late_feed_accepted = session.feed(_even_pcm(160))
    interim_after_revoke = view.active_interim

    # Inject a racing late final and end on the wire after permission-denied error.
    wire_with_racing_final = [
        *view.events,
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
    recovery_id = "rec-fault-perm-recovery-2"
    recovery_recognizer = _FaultDemoRecognizer(
        interim_text="权限已恢复...",
        final_text="权限已恢复 local dictation resumed",
    )
    recovery_view = _LiveInterimView()
    recovery_releases = 0

    def on_recovery_release() -> None:
        nonlocal recovery_releases
        recovery_releases += 1

    recovery_session = DecodeSession(
        recovery_recognizer,
        recording_id=recovery_id,
        on_event=recovery_view,
        on_release=on_recovery_release,
    )
    recovery_session.feed(_even_pcm(320))
    recovery_session.drain()
    recovery_outcome = recovery_session.stop()
    recovery_replay = replay_voice_stream_events(recovery_view.events, recording_id=recovery_id)

    emitted_error = next((ev for ev in view.events if ev.get("type") == "error"), None)
    passed = (
        interim_before_revoke == "打开 Open Local Voice Runtime"
        and interim_after_revoke == ""
        and outcome.status == "revoked"
        and outcome.text == ""
        and late_feed_accepted is False
        and session.stats()["ignored_chunks"] == 1
        and recognizer.end_calls == 1
        and callback_order == ["release", "terminal"]
        and len(terminal_outcomes) == 1
        and terminal_outcomes[0].status == "revoked"
        and emitted_error == {"type": "error", "code": "permission-denied", "recordingId": recording_id}
        and replay["status"] == "error"
        and replay["confirmedText"] == ""
        and replay["confirmedSegments"] == []
        and replay["rejectedCounts"]["terminal"] == 2
        and recovery_outcome.status == "completed"
        and recovery_releases == 1
        and recovery_recognizer.end_calls == 1
        and recovery_replay["confirmedText"] == "权限已恢复 local dictation resumed"
    )

    return {
        "scenario": "permission-denied",
        "passed": passed,
        "outcomeStatus": outcome.status,
        "emittedError": emitted_error,
        "interimBeforeRevoke": interim_before_revoke,
        "interimAfterRevoke": interim_after_revoke,
        "endUttCalls": recognizer.end_calls,
        "releaseCalls": callback_order.count("release"),
        "terminalCalls": callback_order.count("terminal"),
        "callbackOrder": callback_order,
        "lateFeedAccepted": late_feed_accepted,
        "sessionStats": session.stats(),
        "confirmedText": replay["confirmedText"],
        "confirmedSegments": replay["confirmedSegments"],
        "wireReplay": replay,
        "recovery": {
            "recordingId": recovery_id,
            "status": recovery_outcome.status,
            "releaseCalls": recovery_releases,
            "endUttCalls": recovery_recognizer.end_calls,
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
