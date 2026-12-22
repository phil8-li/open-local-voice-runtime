"""Automated tests for runnable cross-runtime replay, consumer, and fault examples."""
from __future__ import annotations

import ast
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave

from local_voice import SAMPLE_RATE, SAMPLE_WIDTH, replay_voice_stream_events

REPO_ROOT = Path(__file__).resolve().parent
EXAMPLES_DIR = REPO_ROOT / "examples"
NODE_BIN = shutil.which("node")

EXPECTED_INTERIM_1 = "打开 open local..."
EXPECTED_INTERIM_2 = "打开 Open Local Voice Runtime 测试 Kubernetes"
EXPECTED_FINAL = "打开 Open Local Voice Runtime 测试 Kubernetes 部署"


def _run_cmd(cmd: list[str], *, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=REPO_ROOT,
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def _load_example_module(name: str):
    if str(EXAMPLES_DIR) not in sys.path:
        sys.path.insert(0, str(EXAMPLES_DIR))
    return __import__(name)


class ReplayParityExampleTests(unittest.TestCase):
    def test_python_pcm_generation_and_wav_input_without_node(self) -> None:
        mod = _load_example_module("replay_parity")
        pcm = mod.generate_deterministic_pcm()
        self.assertEqual(len(pcm), mod.DEFAULT_TRACK_BYTES)
        self.assertEqual(len(pcm) % SAMPLE_WIDTH, 0)

        with TemporaryDirectory() as tmpdir:
            wav_path = Path(tmpdir) / "track.wav"
            with wave.open(str(wav_path), "wb") as wav_file:
                wav_file.setparams((1, SAMPLE_WIDTH, SAMPLE_RATE, 0, "NONE", ""))
                wav_file.writeframes(pcm)
            loaded = mod.load_pcm_input(wav_path)
            self.assertEqual(loaded, pcm)

        stop_trace = mod.produce_stop_wire_stream(pcm)
        abort_trace = mod.produce_abort_wire_stream(pcm)
        self.assertGreater(stop_trace["odd_chunk_count"], 0)
        self.assertEqual(stop_trace["pcm_sha256"], abort_trace["pcm_sha256"])

        stop_replay = replay_voice_stream_events(
            stop_trace["ndjson_lines"], recording_id=stop_trace["recording_id"]
        )
        abort_replay = replay_voice_stream_events(
            abort_trace["ndjson_lines"], recording_id=abort_trace["recording_id"]
        )
        self.assertEqual(stop_replay["confirmedText"], EXPECTED_FINAL)
        self.assertEqual(abort_replay["confirmedText"], "")
        self.assertEqual(abort_replay["confirmedSegments"], [])

    @unittest.skipUnless(NODE_BIN, "node binary not found on PATH")
    def test_replay_parity_cli_exact_python_typescript_equality(self) -> None:
        proc = _run_cmd([sys.executable, str(EXAMPLES_DIR / "replay_parity.py"), "--json"])
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        data = json.loads(proc.stdout)

        self.assertTrue(data["parity_ok"], data["checks"])
        self.assertEqual(data["sample_origin"], "synthetic")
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
        self.assertGreater(cancel_mid["python"]["rejectedCounts"]["terminal"], 0)

    @unittest.skipUnless(NODE_BIN, "node binary not found on PATH")
    def test_replay_parity_node_reads_ndjson_file(self) -> None:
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
                    "--file",
                    str(ndjson_path),
                    "--recording-id",
                    stop_trace["recording_id"],
                ]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout), expected)


class CliTranscribeExampleTests(unittest.TestCase):
    def test_cli_demo_stop_and_abort_json(self) -> None:
        stop_proc = _run_cmd([sys.executable, str(EXAMPLES_DIR / "cli_transcribe.py"), "--demo", "--json"])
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

    def test_cli_capabilities_and_invalid_wav_handling(self) -> None:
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

        # Valid WAV delegates cleanly to local_voice.transcribe().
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

            # Corrupt WAV exits 2 cleanly with JSON error (no traceback).
            bad_wav = Path(tmpdir) / "bad.wav"
            bad_wav.write_bytes(b"NOT_A_WAV_FILE")
            out = io.StringIO()
            with patch("sys.stdout", out):
                code = mod.main([str(bad_wav), "--json"])
            self.assertEqual(code, 2)
            payload = json.loads(out.getvalue())
            self.assertIn("error", payload)


class HeadlessStreamExampleTests(unittest.TestCase):
    def test_headless_stream_python_demo_stop_and_abort(self) -> None:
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
        self.assertEqual(abort_data["replay"]["status"], "cancelled")
        self.assertEqual(abort_data["replay"]["confirmedText"], "")
        self.assertEqual(abort_data["replay"]["confirmedSegments"], [])

    @unittest.skipUnless(NODE_BIN, "node binary not found on PATH")
    def test_headless_stream_node_demo_stop_and_abort(self) -> None:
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
        self.assertEqual(
            stop_data["capabilities"]["defaultPocketSphinx"]["languages"]["zh-en"]["status"],
            "unavailable",
        )

        abort_proc = _run_cmd(
            [NODE_BIN, str(EXAMPLES_DIR / "headless_stream.mjs"), "--demo", "--abort", "--json"]
        )
        self.assertEqual(abort_proc.returncode, 0, abort_proc.stderr)
        abort_data = json.loads(abort_proc.stdout)
        self.assertEqual(abort_data["consumerState"]["status"], "cancelled")
        self.assertEqual(abort_data["finalInterimText"], "")
        self.assertEqual(abort_data["confirmedText"], "")
        self.assertEqual(abort_data["confirmedSegments"], [])
        self.assertEqual(abort_data["consumerReleaseCount"], 1)
        self.assertEqual(abort_data["router"]["stats"]["activeRecordings"], 0)

        # Also verify stdin NDJSON consumption with explicit --recording-id.
        ndjson_stdin = "\n".join(
            [
                json.dumps({"type": "ready", "recordingId": "rec-stdin-1"}),
                json.dumps(
                    {
                        "type": "transcript",
                        "recordingId": "rec-stdin-1",
                        "segmentId": "seg-0",
                        "revision": 1,
                        "text": EXPECTED_FINAL,
                        "isFinal": True,
                    },
                    ensure_ascii=False,
                ),
                json.dumps({"type": "end", "recordingId": "rec-stdin-1"}),
            ]
        ) + "\n"
        stdin_proc = _run_cmd(
            [NODE_BIN, str(EXAMPLES_DIR / "headless_stream.mjs"), "--recording-id", "rec-stdin-1", "--json"],
            input_text=ndjson_stdin,
        )
        self.assertEqual(stdin_proc.returncode, 0, stdin_proc.stderr)
        stdin_data = json.loads(stdin_proc.stdout)
        self.assertEqual(stdin_data["confirmedText"], EXPECTED_FINAL)
        self.assertEqual(stdin_data["router"]["stats"]["activeRecordings"], 0)


class FaultScenarioExampleTests(unittest.TestCase):
    def test_fault_scenarios_python_all_and_individual(self) -> None:
        proc = _run_cmd(
            [sys.executable, str(EXAMPLES_DIR / "fault_scenarios.py"), "--scenario", "all", "--json"]
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        data = json.loads(proc.stdout)
        self.assertTrue(data["allPassed"])
        self.assertEqual(set(data["results"]), {"disconnect", "no-device", "permission-denied"})

        disc = data["results"]["disconnect"]
        self.assertTrue(disc["passed"])
        self.assertEqual(disc["raisedError"]["type"], "InvalidAudioError")
        self.assertEqual(disc["endUttCalls"], 1)
        self.assertEqual(disc["releaseCalls"], 1)
        self.assertEqual(disc["confirmedText"], "")
        self.assertEqual(disc["recovery"]["status"], "completed")

        no_dev = data["results"]["no-device"]
        self.assertTrue(no_dev["passed"])
        self.assertEqual(no_dev["errorCode"], "unsupported")
        self.assertEqual(no_dev["deviceCapability"]["status"], "unavailable")
        self.assertEqual(no_dev["activeSessions"], 0)
        self.assertFalse(no_dev["networkFallback"])
        self.assertEqual(no_dev["confirmedText"], "")

        perm = data["results"]["permission-denied"]
        self.assertTrue(perm["passed"])
        self.assertEqual(perm["outcomeStatus"], "revoked")
        self.assertEqual(perm["emittedError"]["code"], "permission-denied")
        self.assertEqual(perm["releaseCalls"], 1)
        self.assertEqual(perm["endUttCalls"], 1)
        self.assertFalse(perm["lateFeedAccepted"])
        self.assertEqual(perm["confirmedText"], "")
        self.assertEqual(perm["confirmedSegments"], [])

        # Verify single-scenario CLI routing via in-process main() to keep test suite fast.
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
        proc = _run_cmd([NODE_BIN, str(EXAMPLES_DIR / "fault_scenarios.mjs"), "--scenario", "all", "--json"])
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        data = json.loads(proc.stdout)
        self.assertTrue(data["allPassed"])
        self.assertEqual(set(data["results"]), {"disconnect", "no-device", "permission-denied"})

        disc = data["results"]["disconnect"]
        self.assertTrue(disc["passed"])
        self.assertEqual(disc["callbackOrder"], ["release", "terminal"])
        self.assertEqual(disc["confirmedText"], "")
        self.assertEqual(disc["routerActiveRecordings"], 0)
        self.assertEqual(disc["recovery"]["status"], "end")

        no_dev = data["results"]["no-device"]
        self.assertTrue(no_dev["passed"])
        self.assertEqual(no_dev["errorCode"], "unsupported")
        self.assertEqual(no_dev["deviceCapability"]["status"], "unavailable")
        self.assertFalse(no_dev["networkFallback"])
        self.assertEqual(no_dev["routerActiveRecordings"], 0)
        self.assertEqual(no_dev["confirmedText"], "")

        perm = data["results"]["permission-denied"]
        self.assertTrue(perm["passed"])
        self.assertEqual(perm["revokeStatus"], "revoked")
        self.assertEqual(perm["interimAfterRevoke"], "")
        self.assertEqual(perm["callbackOrder"], ["release", "terminal"])
        self.assertEqual(perm["lateFinalRejection"], {"status": "ignored", "reason": "terminal"})
        self.assertEqual(perm["confirmedText"], "")
        self.assertEqual(perm["wirePermissionDenied"]["confirmedText"], "")

        single_proc = _run_cmd(
            [NODE_BIN, str(EXAMPLES_DIR / "fault_scenarios.mjs"), "--scenario", "permission-denied", "--json"]
        )
        self.assertEqual(single_proc.returncode, 0, single_proc.stderr)
        single = json.loads(single_proc.stdout)
        self.assertEqual(list(single["results"]), ["permission-denied"])
        self.assertTrue(single["allPassed"])


class ExampleHygieneTests(unittest.TestCase):
    def test_python_310_syntax_and_zero_personal_paths(self) -> None:
        files = sorted(
            path for path in EXAMPLES_DIR.iterdir() if path.is_file() and path.suffix in (".py", ".mjs")
        )
        self.assertEqual(len(files), 7)
        forbidden = ("/" + "google/src", "/" + "usr/local/google", "/" + "Users/", "C:\\" + "Users\\")
        for path in [*files, REPO_ROOT / "test_examples.py"]:
            content = path.read_text(encoding="utf-8")
            if path.suffix == ".py":
                ast.parse(content, filename=str(path), feature_version=(3, 10))
            for marker in forbidden:
                self.assertNotIn(marker, content, f"Local host path found in {path.name}")


if __name__ == "__main__":
    unittest.main()
