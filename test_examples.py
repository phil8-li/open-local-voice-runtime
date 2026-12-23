"""Automated tests for runnable cross-runtime replay, consumer, and fault examples."""
from __future__ import annotations

import ast
import importlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import types
import unittest
from unittest.mock import patch
import wave

from local_voice import InvalidAudioError, SAMPLE_RATE, SAMPLE_WIDTH, replay_voice_stream_events

REPO_ROOT = Path(__file__).resolve().parent
EXAMPLES_DIR = REPO_ROOT / "examples"
NODE_BIN = shutil.which("node")

EXPECTED_INTERIM_1 = "打开 open local..."
EXPECTED_INTERIM_2 = "打开 Open Local Voice Runtime 测试 Kubernetes"
EXPECTED_FINAL = "打开 Open Local Voice Runtime 测试 Kubernetes 部署"


def _run_cmd(
    cmd: list[str], *, input_text: str | None = None, cwd: Path = REPO_ROOT
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=cwd,
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def _load_example_module(name: str):
    """Import a module from examples/ without leaving EXAMPLES_DIR on sys.path."""
    examples_str = str(EXAMPLES_DIR)
    inserted = False
    if examples_str not in sys.path:
        sys.path.insert(0, examples_str)
        inserted = True
    try:
        return importlib.import_module(name)
    finally:
        if inserted:
            try:
                sys.path.remove(examples_str)
            except ValueError:
                pass


def _write_wav(path: Path, pcm: bytes) -> None:
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setparams((1, SAMPLE_WIDTH, SAMPLE_RATE, 0, "NONE", ""))
        wav_file.writeframes(pcm)


class ReplayParityExampleTests(unittest.TestCase):
    def test_python_pcm_generation_short_wav_and_validation_without_node(self) -> None:
        mod = _load_example_module("replay_parity")
        pcm = mod.generate_deterministic_pcm()
        self.assertEqual(len(pcm), mod.DEFAULT_TRACK_BYTES)
        self.assertEqual(len(pcm) % SAMPLE_WIDTH, 0)

        with TemporaryDirectory() as tmpdir:
            # Standard 1.2s WAV input loads cleanly.
            wav_path = Path(tmpdir) / "track.wav"
            _write_wav(wav_path, pcm)
            self.assertEqual(mod.load_pcm_input(wav_path), pcm)

            # Short 10 ms (320-byte) valid WAV input streams cleanly across all 3 phases.
            short_pcm = mod.generate_deterministic_pcm(sample_count=160)
            short_wav = Path(tmpdir) / "short_10ms.wav"
            _write_wav(short_wav, short_pcm)
            short_loaded = mod.load_pcm_input(short_wav)
            short_stop = mod.produce_stop_wire_stream(short_loaded)
            short_abort = mod.produce_abort_wire_stream(short_loaded)
            self.assertGreater(short_stop["odd_chunk_count"], 0)
            self.assertEqual(short_stop["pcm_sha256"], short_abort["pcm_sha256"])

            short_replay = replay_voice_stream_events(
                short_stop["ndjson_lines"], recording_id=short_stop["recording_id"]
            )
            self.assertEqual(
                [ev["text"] for ev in short_replay["interimHistory"]],
                [EXPECTED_INTERIM_1, EXPECTED_INTERIM_2],
            )
            self.assertEqual(short_replay["confirmedText"], EXPECTED_FINAL)

            # Too-short WAV (<12 bytes) exits 2 cleanly with a clear error message.
            tiny_wav = Path(tmpdir) / "tiny.wav"
            _write_wav(tiny_wav, b"\x00\x01" * 2)
            out = io.StringIO()
            with patch("sys.stdout", out):
                code = mod.main(["--pcm", str(tiny_wav), "--json"])
            self.assertEqual(code, 2)
            payload = json.loads(out.getvalue())
            self.assertFalse(payload["parity_ok"])
            self.assertIn("too short", payload["error"])

        # Verify wire event order exercises open-segment lower revision BEFORE isFinal=True.
        stop_trace = mod.produce_stop_wire_stream(pcm)
        wire_events = [json.loads(line) for line in stop_trace["ndjson_lines"]]
        lower_rev_idx = next(
            i for i, ev in enumerate(wire_events)
            if ev.get("type") == "transcript" and ev.get("revision") == 1 and "out-of-order" in ev.get("text", "")
        )
        final_idx = next(
            i for i, ev in enumerate(wire_events)
            if ev.get("type") == "transcript" and ev.get("revision") == 3 and ev.get("isFinal") is True
        )
        dup_final_idx = next(
            i for i, ev in enumerate(wire_events)
            if ev.get("type") == "transcript" and ev.get("revision") == 4 and ev.get("isFinal") is True
        )
        self.assertLess(lower_rev_idx, final_idx)
        self.assertLess(final_idx, dup_final_idx)

    @unittest.skipUnless(NODE_BIN, "node binary not found on PATH")
    def test_replay_parity_cli_exact_python_typescript_equality_under_python_O_and_external_cwd(
        self,
    ) -> None:
        # Execute under python3 -O from an external cwd to prove zero reliance on assert or repo cwd.
        with TemporaryDirectory() as tmpdir:
            proc = _run_cmd(
                [sys.executable, "-O", str(EXAMPLES_DIR / "replay_parity.py"), "--json"],
                cwd=Path(tmpdir),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            data = json.loads(proc.stdout)

            self.assertTrue(data["parity_ok"], data["checks"])
            self.assertEqual(data["sample_origin"], "synthetic")
            self.assertEqual(data["recognizer_origin"], "synthetic")
            self.assertGreater(data["pcm"]["odd_byte_chunks"], 0)

            stop = data["scenarios"]["stop"]
            self.assertEqual(stop["python"], stop["typescript"])
            self.assertEqual(stop["python"]["status"], "end")
            self.assertEqual(
                [ev["text"] for ev in stop["python"]["interimHistory"]],
                [EXPECTED_INTERIM_1, EXPECTED_INTERIM_2],
            )
            self.assertEqual(len(stop["python"]["confirmedSegments"]), 1)
            self.assertEqual(stop["python"]["confirmedText"], EXPECTED_FINAL)
            self.assertIn("timestamps", stop["python"]["confirmedSegments"][0])
            self.assertEqual(
                stop["python"]["rejectedCounts"],
                {
                    "invalid": 0,
                    "terminal": 1,
                    "recording-mismatch": 1,
                    "stale-or-duplicate": 2,
                    "segment-limit": 0,
                    "backpressure": 0,
                },
            )

            abort = data["scenarios"]["abort"]
            self.assertEqual(abort["python"], abort["typescript"])
            self.assertEqual(abort["python"]["status"], "error")
            self.assertEqual(abort["python"]["confirmedText"], "")
            self.assertEqual(abort["python"]["confirmedSegments"], [])
            self.assertEqual(abort["python"]["rejectedCounts"]["terminal"], 2)

            cancel_mid = data["scenarios"]["cancel_after_index"]
            self.assertEqual(cancel_mid["python"], cancel_mid["typescript"])
            self.assertEqual(cancel_mid["python"]["status"], "cancelled")
            self.assertEqual(cancel_mid["python"]["confirmedText"], "")
            self.assertEqual(cancel_mid["python"]["confirmedSegments"], [])
            self.assertEqual(cancel_mid["python"]["rejectedCounts"]["terminal"], 6)

            # Verify --pcm user_supplied origin on a short 10 ms WAV.
            mod = _load_example_module("replay_parity")
            short_wav = Path(tmpdir) / "short_10ms.wav"
            _write_wav(short_wav, mod.generate_deterministic_pcm(sample_count=160))
            pcm_report = mod.verify_cross_runtime_parity(
                mod.load_pcm_input(short_wav), sample_origin="user_supplied", node_bin=NODE_BIN
            )
            self.assertTrue(pcm_report["parity_ok"], pcm_report["checks"])
            self.assertEqual(pcm_report["sample_origin"], "user_supplied")
            self.assertEqual(pcm_report["recognizer_origin"], "synthetic")

    @unittest.skipUnless(NODE_BIN, "node binary not found on PATH")
    def test_replay_parity_node_demo_file_flag_equals_and_conflict(self) -> None:
        # --demo exercises adversarial rejections standalone.
        demo_proc = _run_cmd([NODE_BIN, str(EXAMPLES_DIR / "replay_parity.mjs"), "--demo"])
        self.assertEqual(demo_proc.returncode, 0, demo_proc.stderr)
        demo_data = json.loads(demo_proc.stdout)
        self.assertEqual(demo_data["status"], "end")
        self.assertEqual(demo_data["confirmedText"], EXPECTED_FINAL)
        self.assertEqual(demo_data["rejectedCounts"]["recording-mismatch"], 1)
        self.assertEqual(demo_data["rejectedCounts"]["stale-or-duplicate"], 2)
        self.assertEqual(demo_data["rejectedCounts"]["terminal"], 1)

        # --file=<path> and --recording-id=<id> work with node:util parseArgs.
        mod = _load_example_module("replay_parity")
        stop_trace = mod.produce_stop_wire_stream(mod.generate_deterministic_pcm())
        expected = replay_voice_stream_events(
            stop_trace["ndjson_lines"], recording_id=stop_trace["recording_id"]
        )
        with TemporaryDirectory() as tmpdir:
            ndjson_path = Path(tmpdir) / "events.ndjson"
            ndjson_path.write_text("\n".join(stop_trace["ndjson_lines"]) + "\n", encoding="utf-8")
            proc = _run_cmd(
                [
                    NODE_BIN,
                    str(EXAMPLES_DIR / "replay_parity.mjs"),
                    f"--file={ndjson_path}",
                    f"--recording-id={stop_trace['recording_id']}",
                ],
                cwd=Path(tmpdir),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout), expected)

            # Conflicting --demo and --file rejected with exit code 2.
            conflict_proc = _run_cmd(
                [NODE_BIN, str(EXAMPLES_DIR / "replay_parity.mjs"), "--demo", f"--file={ndjson_path}"]
            )
            self.assertEqual(conflict_proc.returncode, 2)


class CliTranscribeExampleTests(unittest.TestCase):
    def test_cli_demo_stop_and_abort_json(self) -> None:
        with TemporaryDirectory() as tmpdir:
            stop_proc = _run_cmd(
                [sys.executable, str(EXAMPLES_DIR / "cli_transcribe.py"), "--demo", "--json"],
                cwd=Path(tmpdir),
            )
        self.assertEqual(stop_proc.returncode, 0, stop_proc.stderr)
        stop_data = json.loads(stop_proc.stdout)
        self.assertEqual(stop_data["mode"], "demo")
        self.assertEqual(stop_data["action"], "stop")
        self.assertEqual(stop_data["outcome_status"], "completed")
        self.assertEqual(stop_data["release_calls"], 1)
        self.assertGreater(stop_data["odd_byte_chunks"], 0)
        self.assertEqual(stop_data["interim_history"], [EXPECTED_INTERIM_1, EXPECTED_INTERIM_2])
        self.assertEqual(stop_data["confirmed_text"], EXPECTED_FINAL)
        self.assertEqual(len(stop_data["confirmed_segments"]), 1)

        abort_proc = _run_cmd(
            [sys.executable, str(EXAMPLES_DIR / "cli_transcribe.py"), "--demo", "--abort", "--json"]
        )
        self.assertEqual(abort_proc.returncode, 0, abort_proc.stderr)
        abort_data = json.loads(abort_proc.stdout)
        self.assertEqual(abort_data["action"], "abort")
        self.assertEqual(abort_data["outcome_status"], "cancelled")
        self.assertEqual(abort_data["release_calls"], 1)
        self.assertEqual(abort_data["interim_history"], [EXPECTED_INTERIM_1, EXPECTED_INTERIM_2])
        self.assertEqual(abort_data["confirmed_text"], "")
        self.assertEqual(abort_data["confirmed_segments"], [])

    def test_cli_capabilities_wav_and_invalid_wav_handling(self) -> None:
        cap_proc = _run_cmd(
            [sys.executable, str(EXAMPLES_DIR / "cli_transcribe.py"), "--capabilities", "--json"]
        )
        self.assertEqual(cap_proc.returncode, 0, cap_proc.stderr)
        cap_data = json.loads(cap_proc.stdout)
        self.assertTrue(all(cap_data["checks"].values()), cap_data["checks"])

        default_langs = cap_data["default_provider"]["languages"]
        self.assertEqual(default_langs["en"]["status"], "available")
        self.assertEqual(default_langs["en-US"]["status"], "available")
        for zh_tag in ("zh", "zh-CN", "zh-en"):
            self.assertEqual(default_langs[zh_tag]["status"], "unavailable")
            self.assertTrue(default_langs[zh_tag]["reason"])

        custom = cap_data["custom_bilingual_provider"]
        self.assertEqual(custom["languages"]["zh-en"]["status"], "available")
        self.assertEqual(custom["hotwords"]["status"], "available")
        self.assertEqual(custom["timestamps"]["status"], "available")

        mod = _load_example_module("cli_transcribe")
        with TemporaryDirectory() as tmpdir:
            ok_wav = Path(tmpdir) / "ok.wav"
            ok_wav.write_bytes(b"RIFF")
            out = io.StringIO()
            with patch.object(mod, "transcribe", return_value="go forward ten meters") as mock_tx, patch(
                "sys.stdout", out
            ):
                code = mod.main([str(ok_wav), "--json"])
            self.assertEqual(code, 0)
            mock_tx.assert_called_once_with(ok_wav)
            self.assertEqual(json.loads(out.getvalue())["text"], "go forward ten meters")

            bad_wav = Path(tmpdir) / "bad.wav"
            bad_wav.write_bytes(b"NOT_A_WAV_FILE")
            out = io.StringIO()
            with patch("sys.stdout", out):
                code = mod.main([str(bad_wav), "--json"])
            self.assertEqual(code, 2)
            self.assertIn("error", json.loads(out.getvalue()))


class HeadlessStreamExampleTests(unittest.TestCase):
    def test_headless_stream_python_demo_stop_abort_and_post_end_interim(self) -> None:
        stop_proc = _run_cmd([sys.executable, str(EXAMPLES_DIR / "headless_stream.py"), "--demo", "--json"])
        self.assertEqual(stop_proc.returncode, 0, stop_proc.stderr)
        stop_data = json.loads(stop_proc.stdout)
        self.assertEqual(stop_data["runtime"], "python")
        self.assertEqual(stop_data["invalidFrames"], 1)
        self.assertEqual(stop_data["replay"]["status"], "end")
        self.assertEqual(stop_data["replay"]["confirmedText"], EXPECTED_FINAL)
        self.assertEqual(stop_data["replay"]["rejectedCounts"]["invalid"], 1)
        self.assertEqual(stop_data["replay"]["rejectedCounts"]["recording-mismatch"], 1)
        self.assertEqual(stop_data["replay"]["rejectedCounts"]["stale-or-duplicate"], 2)
        self.assertEqual(
            stop_data["capabilities"]["defaultPocketSphinx"]["languages"]["zh"]["status"],
            "unavailable",
        )

        abort_proc = _run_cmd(
            [sys.executable, str(EXAMPLES_DIR / "headless_stream.py"), "--demo", "--abort", "--json"]
        )
        self.assertEqual(abort_proc.returncode, 0, abort_proc.stderr)
        abort_data = json.loads(abort_proc.stdout)
        self.assertEqual(abort_data["abortIndex"], 3)
        self.assertEqual(abort_data["replay"]["status"], "cancelled")
        self.assertEqual(abort_data["replay"]["confirmedText"], "")
        self.assertEqual(abort_data["replay"]["confirmedSegments"], [])
        self.assertEqual(len(abort_data["reducedTranscripts"]), 2)
        self.assertTrue(all(not item["isFinal"] for item in abort_data["reducedTranscripts"]))
        self.assertEqual(
            abort_data["replay"]["rejectedCounts"],
            {
                "invalid": 0,
                "terminal": 5,
                "recording-mismatch": 1,
                "stale-or-duplicate": 0,
                "segment-limit": 0,
                "backpressure": 0,
            },
        )

        # Late post-end interim must NOT shift --abort past isFinal/end.
        mod = _load_example_module("headless_stream")
        tricky_lines = [
            json.dumps({"type": "ready", "recordingId": "r-late"}),
            json.dumps({"type": "transcript", "recordingId": "r-late", "segmentId": "s0", "revision": 1, "text": "partial", "isFinal": False}),
            json.dumps({"type": "transcript", "recordingId": "r-late", "segmentId": "s0", "revision": 2, "text": "SHOULD_NOT_COMMIT", "isFinal": True}),
            json.dumps({"type": "end", "recordingId": "r-late"}),
            json.dumps({"type": "transcript", "recordingId": "r-late", "segmentId": "s1", "revision": 1, "text": "post-end-interim", "isFinal": False}),
        ]
        tricky = mod.consume_ndjson_headlessly(tricky_lines, recording_id="r-late", abort=True)
        self.assertEqual(tricky["abortIndex"], 1)
        self.assertEqual(tricky["replay"]["status"], "cancelled")
        self.assertEqual(tricky["replay"]["confirmedText"], "")
        self.assertEqual(len(tricky["reducedTranscripts"]), 1)
        self.assertFalse(tricky["reducedTranscripts"][0]["isFinal"])

    @unittest.skipUnless(NODE_BIN, "node binary not found on PATH")
    def test_headless_stream_node_demo_abort_parity_and_post_end_interim(self) -> None:
        stop_proc = _run_cmd([NODE_BIN, str(EXAMPLES_DIR / "headless_stream.mjs"), "--demo", "--json"])
        self.assertEqual(stop_proc.returncode, 0, stop_proc.stderr)
        stop_data = json.loads(stop_proc.stdout)
        self.assertEqual(stop_data["runtime"], "typescript")
        self.assertEqual(stop_data["invalidFrames"], 1)
        self.assertEqual(stop_data["confirmedText"], EXPECTED_FINAL)
        self.assertEqual(len(stop_data["confirmedSegments"]), 1)
        self.assertEqual(stop_data["consumerReleaseCount"], 1)
        self.assertEqual(stop_data["router"]["stats"]["activeRecordings"], 0)
        self.assertEqual(stop_data["consumerStats"]["rejections"]["invalid"], 1)
        self.assertEqual(stop_data["consumerStats"]["rejections"]["recording-mismatch"], 1)
        self.assertEqual(stop_data["consumerStats"]["rejections"]["stale-or-duplicate"], 2)

        abort_proc = _run_cmd(
            [NODE_BIN, str(EXAMPLES_DIR / "headless_stream.mjs"), "--demo", "--abort", "--json"]
        )
        self.assertEqual(abort_proc.returncode, 0, abort_proc.stderr)
        abort_data = json.loads(abort_proc.stdout)
        # Exact abort parity with headless_stream.py: same abortIndex, same rejections, zero post-abort finals.
        self.assertEqual(abort_data["abortIndex"], 3)
        self.assertEqual(abort_data["consumerState"]["status"], "cancelled")
        self.assertEqual(abort_data["finalInterimText"], "")
        self.assertEqual(abort_data["confirmedText"], "")
        self.assertEqual(abort_data["confirmedSegments"], [])
        self.assertEqual(len(abort_data["reducedTranscripts"]), 2)
        self.assertTrue(all(not item["isFinal"] for item in abort_data["reducedTranscripts"]))
        self.assertEqual(
            abort_data["consumerStats"]["rejections"],
            {
                "invalid": 0,
                "terminal": 5,
                "recording-mismatch": 1,
                "stale-or-duplicate": 0,
                "segment-limit": 0,
                "backpressure": 0,
            },
        )
        self.assertEqual(abort_data["consumerReleaseCount"], 1)
        self.assertEqual(abort_data["router"]["stats"]["activeRecordings"], 0)

        # Late post-end interim via stdin with --abort still aborts BEFORE final commits.
        tricky_stdin = "\n".join(
            [
                json.dumps({"type": "ready", "recordingId": "r-late"}),
                json.dumps({"type": "transcript", "recordingId": "r-late", "segmentId": "s0", "revision": 1, "text": "partial", "isFinal": False}),
                json.dumps({"type": "transcript", "recordingId": "r-late", "segmentId": "s0", "revision": 2, "text": "SHOULD_NOT_COMMIT", "isFinal": True}),
                json.dumps({"type": "end", "recordingId": "r-late"}),
                json.dumps({"type": "transcript", "recordingId": "r-late", "segmentId": "s1", "revision": 1, "text": "post-end-interim", "isFinal": False}),
            ]
        ) + "\n"
        stdin_proc = _run_cmd(
            [NODE_BIN, str(EXAMPLES_DIR / "headless_stream.mjs"), "--recording-id=r-late", "--abort", "--json"],
            input_text=tricky_stdin,
        )
        self.assertEqual(stdin_proc.returncode, 0, stdin_proc.stderr)
        stdin_data = json.loads(stdin_proc.stdout)
        self.assertEqual(stdin_data["abortIndex"], 1)
        self.assertEqual(stdin_data["consumerState"]["status"], "cancelled")
        self.assertEqual(stdin_data["confirmedText"], "")
        self.assertEqual(len(stdin_data["reducedTranscripts"]), 1)
        self.assertFalse(stdin_data["reducedTranscripts"][0]["isFinal"])

        # Conflicting --demo and --file rejected with exit code 2.
        conflict = _run_cmd(
            [NODE_BIN, str(EXAMPLES_DIR / "headless_stream.mjs"), "--demo", "--file=unused.ndjson"]
        )
        self.assertEqual(conflict.returncode, 2)


class FaultScenarioExampleTests(unittest.TestCase):
    def test_fault_scenarios_python_all_and_individual(self) -> None:
        with TemporaryDirectory() as tmpdir:
            proc = _run_cmd(
                [sys.executable, str(EXAMPLES_DIR / "fault_scenarios.py"), "--scenario", "all", "--json"],
                cwd=Path(tmpdir),
            )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        data = json.loads(proc.stdout)
        self.assertTrue(data["allPassed"])
        self.assertEqual(set(data["results"]), {"disconnect", "no-device", "permission-denied"})

        disc = data["results"]["disconnect"]
        self.assertTrue(disc["passed"])
        self.assertEqual(disc["raisedError"]["type"], "InvalidAudioError")
        self.assertEqual(disc["interimBeforeFault"], "打开 Open Local...")
        self.assertEqual(disc["interimAfterFault"], "")
        self.assertEqual(disc["endUttCalls"], 1)
        self.assertEqual(disc["releaseCalls"], 1)
        self.assertEqual(disc["confirmedText"], "")
        self.assertTrue(disc["midStreamException"]["passed"])
        self.assertEqual(disc["midStreamException"]["raisedError"]["type"], "RuntimeError")
        self.assertEqual(disc["midStreamException"]["interimBeforeFault"], "打开 Kubernetes...")
        self.assertEqual(disc["midStreamException"]["interimAfterFault"], "")
        self.assertEqual(disc["midStreamException"]["endUttCalls"], 1)
        self.assertEqual(disc["recovery"]["releaseCalls"], 1)

        no_dev = data["results"]["no-device"]
        self.assertTrue(no_dev["passed"])
        self.assertEqual(no_dev["errorCode"], "unsupported")
        self.assertEqual(no_dev["deviceCapability"]["status"], "unavailable")
        self.assertEqual(no_dev["recognizerStartCalls"], 0)
        self.assertEqual(no_dev["activeSessions"], 0)
        self.assertEqual(no_dev["confirmedText"], "")
        self.assertEqual(no_dev["recovery"]["releaseCalls"], 1)

        perm = data["results"]["permission-denied"]
        self.assertTrue(perm["passed"])
        self.assertEqual(perm["outcomeStatus"], "revoked")
        self.assertEqual(perm["interimBeforeRevoke"], "打开 Open Local Voice Runtime")
        self.assertEqual(perm["interimAfterRevoke"], "")
        self.assertEqual(perm["emittedError"]["code"], "permission-denied")
        self.assertEqual(perm["releaseCalls"], 1)
        self.assertEqual(perm["endUttCalls"], 1)
        self.assertFalse(perm["lateFeedAccepted"])
        self.assertEqual(perm["confirmedText"], "")
        self.assertEqual(perm["recovery"]["releaseCalls"], 1)

        mod = _load_example_module("fault_scenarios")
        for scenario in ("disconnect", "no-device", "permission-denied"):
            buf = io.StringIO()
            with patch("sys.stdout", buf):
                code = mod.main(["--scenario", scenario, "--json"])
            self.assertEqual(code, 0)
            single = json.loads(buf.getvalue())
            self.assertEqual(list(single["results"]), [scenario])
            self.assertTrue(single["allPassed"])

    @unittest.skipUnless(NODE_BIN, "node binary not found on PATH")
    def test_fault_scenarios_node_all_and_individual(self) -> None:
        with TemporaryDirectory() as tmpdir:
            proc = _run_cmd(
                [NODE_BIN, str(EXAMPLES_DIR / "fault_scenarios.mjs"), "--scenario=all", "--json"],
                cwd=Path(tmpdir),
            )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        data = json.loads(proc.stdout)
        self.assertTrue(data["allPassed"])
        self.assertEqual(set(data["results"]), {"disconnect", "no-device", "permission-denied"})

        disc = data["results"]["disconnect"]
        self.assertTrue(disc["passed"])
        self.assertEqual(disc["interimBeforeDisconnect"], "打开 Open Local...")
        self.assertEqual(disc["interimAfterDisconnect"], "")
        self.assertEqual(disc["callbackOrder"], ["release", "terminal"])
        self.assertEqual(disc["routerCallbackOrder"], ["release", "terminal"])
        self.assertEqual(disc["confirmedText"], "")
        self.assertEqual(disc["routerActiveRecordings"], 0)
        self.assertEqual(disc["recovery"]["releaseCalls"], 1)

        no_dev = data["results"]["no-device"]
        self.assertTrue(no_dev["passed"])
        self.assertEqual(no_dev["errorCode"], "unsupported")
        self.assertEqual(no_dev["deviceCapability"]["status"], "unavailable")
        self.assertEqual(no_dev["routerReleaseCalls"], 1)
        self.assertEqual(no_dev["routerActiveRecordings"], 0)
        self.assertEqual(no_dev["confirmedText"], "")
        self.assertEqual(no_dev["recovery"]["releaseCalls"], 1)

        perm = data["results"]["permission-denied"]
        self.assertTrue(perm["passed"])
        self.assertEqual(perm["interimBeforeRevoke"], "打开 Open Local Voice Runtime")
        self.assertEqual(perm["interimAfterRevoke"], "")
        self.assertEqual(perm["revokeStatus"], "revoked")
        self.assertEqual(perm["callbackOrder"], ["release", "terminal"])
        self.assertEqual(perm["routerReleaseCalls"], 1)
        self.assertEqual(perm["lateFinalRejection"], {"status": "ignored", "reason": "terminal"})
        self.assertEqual(perm["confirmedText"], "")
        self.assertEqual(perm["wirePermissionDenied"]["interimBeforeError"], "partial before wire permission-denied")
        self.assertEqual(perm["wirePermissionDenied"]["interimAfterError"], "")
        self.assertEqual(perm["wirePermissionDenied"]["confirmedText"], "")
        self.assertEqual(perm["recovery"]["releaseCalls"], 1)

        single_proc = _run_cmd(
            [NODE_BIN, str(EXAMPLES_DIR / "fault_scenarios.mjs"), "--scenario=permission-denied", "--json"]
        )
        self.assertEqual(single_proc.returncode, 0, single_proc.stderr)
        single = json.loads(single_proc.stdout)
        self.assertEqual(list(single["results"]), ["permission-denied"])
        self.assertTrue(single["allPassed"])


class LiveExampleTests(unittest.TestCase):
    @unittest.skipIf(NODE_BIN is None, "node is required")
    def test_live_view_shows_commits_gaps_and_an_incomplete_recording(self) -> None:
        view = str(EXAMPLES_DIR / "live_view.mjs")
        demo = _run_cmd([NODE_BIN, view, "--demo"])
        self.assertEqual(demo.returncode, 0, demo.stderr)
        self.assertEqual(demo.stdout.splitlines(), [
            "00:00:00  我们明天再讨论",
            "00:00:02  (3.0 s missing: device-change)",
            "00:00:05  open source 项目",
            "completed: 00:00:07, 3.0 s missing",
        ])
        lines = ["", "not json", json.dumps({"type": "input", "recordingId": "r", "endSample": 32000}), "secret words"]
        cut = _run_cmd([NODE_BIN, view], input_text="\n".join(lines))
        self.assertEqual(cut.returncode, 3)
        self.assertEqual(cut.stdout, "recoverable: 00:00:02, 0.0 s missing\n")
        self.assertEqual(cut.stderr, "2 events were not valid here\n")
        self.assertEqual(_run_cmd([NODE_BIN, view], input_text="").returncode, 3)

    @unittest.skipIf(NODE_BIN is None, "node is required")
    def test_live_view_ignores_events_with_an_unusable_recording_id(self) -> None:
        events = [{"type": "input", "recordingId": bad, "endSample": 16000} for bad in ("x" * 129, "", 7, None)]
        lines = [json.dumps(event) for event in events] + ["null", "7", json.dumps({"type": "input"})]
        lines += [json.dumps({"type": "input", "recordingId": "r", "endSample": 32000})]
        view = _run_cmd([NODE_BIN, str(EXAMPLES_DIR / "live_view.mjs")], input_text="\n".join(lines))
        self.assertEqual(view.returncode, 3)
        self.assertEqual(view.stdout, "recoverable: 00:00:02, 0.0 s missing\n")
        self.assertEqual(view.stderr, "7 events were not valid here\n")

    def test_live_closes_the_file_and_the_engine_on_every_way_out(self) -> None:
        """A stand-in for the runtime, so this runs without an engine."""
        for problem in (None, "engine", "session", "open"):
            closed: list[str] = []
            fed: list[bytes] = []

            class Audio:
                def __enter__(self):
                    return self

                def __exit__(self, *_: object) -> None:
                    closed.append("file")

                def read(self, *, chunk_samples: int):
                    yield b"\1\0" * chunk_samples

            def open_audio(path: str) -> Audio:
                if problem == "open":
                    raise InvalidAudioError("Truncated WAV chunk header")
                return Audio()

            class Host:
                def __init__(self, engine: object) -> None:
                    pass

                def start(self, done) -> None:
                    done(EngineError("engine-failed", "It did not load", "Try again") if problem == "engine"
                         else types.SimpleNamespace(name="stand-in"))

                def close(self) -> None:
                    closed.append("engine")

            class EngineError(Exception):
                def __init__(self, code: str, detail: str, hint: str) -> None:
                    self.detail, self.hint = detail, hint

            class Session:
                def __init__(self, *_: object, **__: object) -> None:
                    pass

                def feed(self, pcm: bytes, *, timeout: float | None) -> bool:
                    if problem == "session":
                        raise RuntimeError("callback failed")
                    fed.append(pcm)
                    return True

                def finish(self) -> object:
                    return types.SimpleNamespace(state="completed")

                def cancel(self) -> None:
                    closed.append("session")

            runtime = types.ModuleType("local_voice_runtime")
            for name in ("Commit", "End", "EngineInfo", "EnergyVad", "Event", "Partial", "Problem", "Recognition", "RecognitionRequest"):
                setattr(runtime, name, type(name, (), {"__init__": lambda self, *_: None}))
            vars(runtime).update(SAMPLE_RATE=SAMPLE_RATE, EngineError=EngineError, EngineHost=Host, LiveSession=Session,
                                 open_audio=open_audio, select_engine=lambda name: object)
            sys.modules.pop("live", None)
            with patch.dict(sys.modules, {"local_voice_runtime": runtime}), patch("sys.argv", ["live.py", "clip.wav"]), \
                    patch("sys.stderr", io.StringIO()) as messages:
                live = _load_example_module("live")
                if problem == "session":
                    with self.assertRaises(RuntimeError):
                        live.main()
                else:
                    self.assertEqual(live.main(), 0 if problem is None else 2)
            sys.modules.pop("live", None)
            with self.subTest(problem):
                self.assertEqual(closed, {
                    None: ["session", "engine", "file"], "engine": ["engine", "file"],
                    "session": ["session", "engine", "file"], "open": [],
                }[problem])
                self.assertEqual(len(fed), 1 if problem is None else 0)
                if problem == "open":
                    self.assertIn("Truncated WAV chunk header", messages.getvalue())

    @unittest.skipUnless((REPO_ROOT / "local_voice_runtime" / "live.py").is_file(), "needs the live runtime")
    def test_live_reads_a_pipe_that_splits_samples(self) -> None:
        """Three writes of odd length, and half a sample at the end."""
        script = (
            "import runpy, sys, local_voice_runtime as r\n"
            "live = runpy.run_path(sys.argv[1])\n"
            "vars(r)['select_engine'] = lambda name: live['DemoEngine']\n"
            "sys.argv = [sys.argv[1], '-']\n"
            "runpy.run_path(sys.argv[0], run_name='__main__')\n"
        )
        with subprocess.Popen(
            [sys.executable, "-c", script, str(EXAMPLES_DIR / "live.py")], cwd=REPO_ROOT,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ) as process:
            for size in (641, 31357, 1):
                process.stdin.write(bytes(size))
                process.stdin.flush()
                time.sleep(0.05)
            out, err = process.communicate(b"\0" * 2, timeout=60)
        self.assertEqual(process.returncode, 0, err.decode())
        self.assertRegex(out.decode(), r"completed: 1\.00 s, 0 gaps\s*$")

    @unittest.skipUnless((REPO_ROOT / "local_voice_runtime" / "live.py").is_file(), "needs the live runtime")
    def test_live_demo_ends_complete_without_a_model(self) -> None:
        demo = _run_cmd([sys.executable, str(EXAMPLES_DIR / "live.py"), "--demo"])
        self.assertEqual(demo.returncode, 0, demo.stderr)
        self.assertIn("go forward ten meters", demo.stdout)
        self.assertIn("then stop", demo.stdout)
        self.assertRegex(demo.stdout, r"completed: 4\.20 s, 0 gaps\n$")

    def test_capture_page_loads_only_its_own_files(self) -> None:
        page = EXAMPLES_DIR / "browser-capture"
        source = "".join((page / name).read_text(encoding="utf-8") for name in ("index.html", "capture.js", "worklet.js"))
        for upload in ("fetch(", "XMLHttpRequest", "WebSocket", "sendBeacon", "localStorage", "https://"):
            self.assertNotIn(upload, source)
        self.assertIn('from "../../dist/pcm.js"', source)


class ExampleHygieneTests(unittest.TestCase):
    def test_workflow_commands_are_valid_yaml(self) -> None:
        """An unquoted `: ` or ` #` breaks the whole file, and then no job runs."""
        workflows = sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml"))
        self.assertEqual([path.name for path in workflows], ["pages.yml", "test.yml"])
        for path in workflows:
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                command = line.partition("- run: ")[2]
                if command and command[0] not in "\"'|":
                    self.assertNotRegex(command, r":(\s|$)|\s#", f"{path.name}:{number}")

    def test_python_310_syntax_executable_package_imports_and_zero_personal_paths(self) -> None:
        example_files = sorted(
            path for path in EXAMPLES_DIR.iterdir() if path.is_file() and path.suffix in (".py", ".mjs")
        )
        self.assertEqual(len(example_files), 10)

        forbidden = (
            "/" + "google/src",
            "/" + "usr/local/google",
            "/" + "home/",
            "/" + "Users/",
            "C:\\" + "Users\\",
        )
        config_files = [
            REPO_ROOT / "test_examples.py",
            REPO_ROOT / "package.json",
            REPO_ROOT / "pyproject.toml",
            REPO_ROOT / ".github" / "workflows" / "test.yml",
        ]

        for path in [*example_files, *config_files]:
            content = path.read_text(encoding="utf-8")
            if path.suffix == ".py":
                ast.parse(content, filename=str(path), feature_version=(3, 10))
            for marker in forbidden:
                self.assertNotIn(marker, content, f"Local host path found in {path.relative_to(REPO_ROOT)}")

        for path in example_files:
            self.assertTrue(os.access(path, os.X_OK), f"Expected executable mode on {path.name}")
            if path.suffix == ".mjs":
                content = path.read_text(encoding="utf-8")
                self.assertIn("@phil8-li/open-local-voice-runtime", content)
                self.assertNotIn("../dist/index.js", content)


if __name__ == "__main__":
    unittest.main()
