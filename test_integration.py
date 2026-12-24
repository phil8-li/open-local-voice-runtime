"""Capture, conversion, a live session, storage, the command and the TypeScript receiver together. No model."""
from __future__ import annotations

from array import array
from contextlib import closing
import json
import math
from pathlib import Path
from queue import SimpleQueue
import shutil
import signal
import subprocess
import sys
import tempfile
from threading import Timer
import unittest

from local_voice_runtime import (
    EnergyVad, EngineHost, EngineInfo, Journal, LiveSession, PcmNormalizer, Problem, Recognition, Spool, to_wire,
)

REPO = Path(__file__).resolve().parent
NODE = shutil.which("node")
R = 16_000
RECEIVE = """
import { readFileSync } from "node:fs"
import { createLongAudioSession } from "./dist/index.js"
const events = readFileSync(0, "utf8").trim().split("\\n").map((line) => JSON.parse(line))
const session = createLongAudioSession({ recordingId: events[0].recordingId })
const commits = [], refused = []
for (const event of events) {
  const result = session.push(event)
  if (result.status === "accepted") commits.push(...result.commits)
  else refused.push([event.type, result.status, result.reason])
}
const { state, finalText, confirmedRange, gapSamples } = session.finish()
console.log(JSON.stringify({ state, finalText, end: confirmedRange.endSample, gapSamples, refused,
  ranges: commits.map(({ startSample, endSample }) => [startSample, endSample]) }))
"""


class Listener:
    """Says one phrase for loud speech and another for quiet speech, and only while there is any."""

    info = EngineInfo("listener")

    def run(self, request):
        samples = array("h", request.pcm)
        if sys.byteorder == "big":
            samples.byteswap()
        peak = max(samples, default=0)
        return Recognition("" if peak < 1000 else "你好" if peak > 9000 else "hello")

    def close(self):
        pass


def tone(seconds, peak, rate=R):
    return [round(peak * math.sin(2 * math.pi * 220 * n / rate)) for n in range(round(seconds * rate))]


def receive(lines):
    """What a TypeScript host sees."""
    done = subprocess.run([NODE, "--input-type=module", "-e", RECEIVE], cwd=REPO, input="\n".join(lines),
                          capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)


@unittest.skipIf(NODE is None, "node is required")
class PipelineTests(unittest.TestCase):
    def test_a_capture_with_lost_audio_and_a_dead_engine_reaches_typescript_exactly(self):
        rate, block, lines, problems = 48_000, 480, [], []
        track = tone(1.2, 12_000, rate) + [0] * rate + tone(1.0, 12_000, rate) + [0] * rate + tone(0.9, 5000, rate)
        source = PcmNormalizer(rate, channels=2)

        def on_event(event):
            if isinstance(event, Problem):
                problems.append(event.code)
                session.resume()
                return
            if hasattr(event, "end_sample"):
                lines.append(json.dumps({"type": "input", "recordingId": "note", "endSample": event.end_sample}))
            lines.append(json.dumps(to_wire(event, "note"), ensure_ascii=False))

        with tempfile.TemporaryDirectory() as folder, \
                closing(EngineHost(Listener, isolation="process")) as host, \
                Journal.open(folder, "note", fsync=False) as journal, Spool(folder, "note") as spool:
            loaded = SimpleQueue()
            host.start(loaded.put)
            self.assertIs(type(loaded.get(timeout=60)), EngineInfo)
            session = LiveSession(host, vad=EnergyVad(), recording_id="note", on_event=on_event, store=journal, spool=spool)
            for at in range(0, len(track), block):
                if at == 1.5 * rate:
                    host._worker.abort()  # The engine process dies in the middle.
                if 1.6 * rate <= at < 1.8 * rate:
                    continue  # The device never delivered 200 ms.
                stereo = array("h", [value for sample in track[at:at + block] for value in (sample, sample)])
                for chunk in source.push(stereo.tobytes(), frame_index=at):
                    self.assertTrue(session.feed(chunk.pcm, start_sample=chunk.start_sample, timeout=None))
            for chunk in source.flush():
                self.assertTrue(session.feed(chunk.pcm, start_sample=chunk.start_sample, timeout=None))
            report = session.finish()
            stored = list(journal.commits())
            self.assertEqual(list(spool.pending()), [])
        self.assertEqual((report.state, report.text, report.gaps), ("completed", "你好你好 hello", 1))
        self.assertEqual(report.end_sample, len(track) // 3)
        gap = next(commit for commit in stored if commit.kind == "gap")
        self.assertAlmostEqual(gap.end_sample - gap.start_sample, 0.2 * R, delta=20)  # The filter's reach at each side.

        seen = receive(lines)
        self.assertEqual(seen, {
            "state": "completed", "finalText": report.text, "end": report.end_sample, "refused": [],
            "gapSamples": gap.end_sample - gap.start_sample,
            "ranges": [[commit.start_sample, commit.end_sample] for commit in stored],
        })
        # The journal alone gives the same recording back.
        again = [json.dumps({"type": "input", "recordingId": "note", "endSample": report.end_sample})]
        again += [json.dumps(to_wire(commit, "note")) for commit in stored]
        self.assertEqual(receive(again), seen)

    @unittest.skipIf(sys.platform == "win32", "SIGKILL")
    def test_a_killed_stream_continues_and_typescript_sees_one_recording(self):
        parts = [(1.0, 12_000), (1.0, 0), (1.0, 5000), (1.0, 0), (1.0, 12_000)]
        pcm = array("h", [value for seconds, peak in parts for value in tone(seconds, peak)]).tobytes()
        script = (
            "import sys; from test_integration import Listener; import local_voice_runtime.engines as engines,"
            "local_voice_runtime.__main__ as command; engines.select_engine = lambda *_, **__: Listener;"
            # A neural detector, where one is installed, rightly hears no speech in a tone.
            "import local_voice_runtime.vad as vad; vad.select_vad = lambda *_: vad.EnergyVad();"
            "sys.exit(command.main(['stream', '--journal', sys.argv[1], '--recording-id', 'note']))"
        )
        with tempfile.TemporaryDirectory() as folder:
            def start():
                process = subprocess.Popen([sys.executable, "-c", script, folder], cwd=REPO, stdin=subprocess.PIPE,
                                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                self.addCleanup(process.kill)
                limit = Timer(60, process.kill)  # Without a final, the loop below would wait for ever.
                limit.start()
                self.addCleanup(limit.cancel)
                return process

            whole = start()
            first = start_text(whole, pcm)
            self.assertEqual(first[-1]["state"], "completed")
            Path(folder).joinpath("done").mkdir()
            for name in Path(folder).glob("*.jsonl"):
                name.rename(Path(folder) / "done" / name.name)

            broken = start()
            broken.stdin.write(pcm[:2 * round(2.5 * R)])
            broken.stdin.flush()
            for line in broken.stdout:  # A host that saw one final and then lost the process.
                if json.loads(line).get("isFinal"):
                    break
            broken.send_signal(signal.SIGKILL)
            broken.communicate()
            with Journal.open(folder, "note") as journal:
                confirmed = journal.stored.confirmed_sample
            self.assertGreater(confirmed, 0)
            second = start_text(start(), pcm[2 * confirmed:])
        for run in (first, second):
            self.assertEqual(receive([json.dumps(event) for event in run]) | {"ranges": None}, {
                "state": "completed", "finalText": "你好 hello 你好", "end": len(pcm) // 2, "gapSamples": 0,
                "refused": [], "ranges": None,
            })


class BenchmarkTests(unittest.TestCase):
    def test_a_killed_recording_loses_nothing(self):
        done = subprocess.run([sys.executable, "bench_runtime.py", "--only", "journal,kills", "--kills", "3"], cwd=REPO,
                              capture_output=True, text=True, timeout=300)
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout)
        self.assertGreaterEqual(result["kills"]["kills"], 3)
        self.assertEqual(set(result["kills"]["faults"].values()), {0})


def start_text(process, pcm):
    out, _ = process.communicate(pcm, timeout=60)
    return [json.loads(line) for line in out.splitlines()]


if __name__ == "__main__":
    unittest.main()
