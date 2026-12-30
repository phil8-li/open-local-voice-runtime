"""Capture, conversion, a live session, storage, the command and the TypeScript receiver together. No model."""
from __future__ import annotations

from array import array
from contextlib import closing
import json
import math
from pathlib import Path
from queue import SimpleQueue
import random
import shutil
import signal
import subprocess
import sys
import tempfile
from threading import Timer
import time
import unittest

from local_voice_runtime import (
    EnergyVad, EngineHost, EngineInfo, Journal, LiveSession, PcmNormalizer, Problem, Recognition, Spool, WireEncoder,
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
        encoder = WireEncoder("note")
        track = tone(1.2, 12_000, rate) + [0] * rate + tone(1.0, 12_000, rate) + [0] * rate + tone(0.9, 5000, rate)
        source = PcmNormalizer(rate, channels=2)

        def on_event(event):
            lines.extend(json.dumps(line, ensure_ascii=False) for line in encoder.encode(event))
            if isinstance(event, Problem):
                problems.append(event.code)
                session.resume()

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
        encoder = WireEncoder("note")
        self.assertEqual(receive([json.dumps(line) for commit in stored for line in encoder.encode(commit)]), seen)

    def test_a_receiver_goes_on_when_the_producer_does(self):
        """It waited for a resume() of its host after one failed write, and refused all text that came later."""
        class Full(Exception):
            pass

        class FlakySpool:
            failures = 0

            def write(self, start_sample, pcm):
                if self.failures:
                    self.failures -= 1
                    raise OSError

            def pending(self):
                return []

            def discard_before(self, sample):
                pass

            def close(self):
                pass

        class BreaksOnce(Listener):
            left = 2  # The session itself tries twice.

            def run(self, request):
                if self.left and max(array("h", request.pcm)) > 9000:
                    self.left -= 1
                    raise Full
                return super().run(request)

        pcm = array("h", tone(1, 5000) + [0] * R + tone(1, 12_000) + [0] * R).tobytes()
        for engine, failures, skip, text in ((Listener, 1, False, "hello 你好"), (BreaksOnce, 0, False, "hello 你好"),
                                             (BreaksOnce, 0, True, "hello")):
            with self.subTest(engine=engine.__name__, skip=skip):
                lines, encoder, spool = [], WireEncoder("note"), FlakySpool()

                def on_event(event):
                    lines.extend(json.dumps(line) for line in encoder.encode(event))
                    if isinstance(event, Problem):
                        session.resume(skip_utterance=skip)

                session = LiveSession(engine, vad=EnergyVad(), recording_id="note", on_event=on_event, spool=spool)
                for at in range(0, len(pcm), 6400):
                    if at == 32_000:
                        spool.failures = failures
                    while not session.feed(pcm[at:at + 6400], timeout=None):
                        pass
                self.assertEqual(session.finish().state, "completed")
                self.assertIn('"error"', "".join(lines))
                seen = receive(lines)
                self.assertEqual((seen["state"], seen["finalText"], seen["refused"], seen["end"]), ("completed", text, [], 4 * R))
                view = subprocess.run([NODE, "examples/live_view.mjs"], cwd=REPO, input="\n".join(lines), capture_output=True,
                                      text=True, timeout=60)
                self.assertEqual((view.returncode, view.stderr), (0, ""))
                self.assertEqual(view.stdout.count("(it goes on)"), 1)

    def test_a_receiver_that_outlives_its_producer_gets_every_text(self):
        """The new process counts revisions from 0, and a partial of the old one had a higher number."""
        lines = [json.dumps(line) for line in (
            {"type": "input", "recordingId": "note", "endSample": 30_000},
            {"type": "transcript", "recordingId": "note", "segmentIndex": 0, "revision": 7, "startSample": 0,
             "endSample": 30_000, "text": "hel", "isFinal": False},
        )]  # The process died here, before its first commit.
        for number, stored in enumerate((0, 1)):
            with tempfile.TemporaryDirectory() as folder, Journal.open(folder, "note", fsync=False) as journal:
                encoder = WireEncoder("note", continued=True)
                if stored:  # Or after a commit that no line told.
                    with LiveSession(Listener, vad=EnergyVad(), recording_id="note", store=journal) as session:
                        session.feed(array("h", tone(1, 5000) + [0] * R).tobytes(), timeout=None)
                        while not journal.stored.next_index:
                            time.sleep(0.001)
                        session._abandon("failed", False)
                heard = [json.dumps(line) for commit in journal.commits() for line in encoder.encode(commit)]
                session = LiveSession(Listener, vad=EnergyVad(), recording_id="note", store=journal,
                                      on_event=lambda event: heard.extend(map(json.dumps, encoder.encode(event))))
                rest = array("h", tone(1, 5000) + [0] * R + tone(1, 12_000) + [0] * R).tobytes()[2 * session.next_sample:]
                session.feed(rest, timeout=None)
                self.assertEqual(session.finish().state, "completed")
            seen = receive(lines + heard)
            self.assertEqual((seen["state"], seen["finalText"]), ("completed", "hello 你好"), number)
            self.assertEqual({kind for kind, *_ in seen["refused"]} - {"input"}, set())  # Known already, in part.

    def test_python_and_typescript_convert_a_capture_with_holes_to_the_same_samples(self):
        """Jumps, repeats and flushes at random. The two converters rounded a jump in a different way."""
        rng, cases = random.Random(20), []
        for _ in range(60):
            rate = rng.choice((8000, 11_025, 16_000, 22_050, 44_100, 47_999, 48_000, 96_000))
            at, calls = rng.choice((0, 0, 12_345)), []
            for _ in range(rng.randint(3, 25)):
                samples = [rng.randint(-32_768, 32_767) for _ in range(rng.choice((1, 3, 100, 480, 1000)))]
                known = rng.random() < 0.7
                if known:
                    at = max(0, at + rng.choice((0, 0, 1, 2, 7, 288, 5000, -1, -50)))
                calls.append([at if known else None, samples, rng.random() < 0.2])
                at += len(samples)
            cases.append({"rate": rate, "start": rng.choice((0, 77)), "calls": calls})
        script = """
        import { readFileSync } from "node:fs"
        import { createPcmNormalizer } from "./dist/pcm.js"
        console.log(JSON.stringify(JSON.parse(readFileSync(0, "utf8")).map(({ rate, start, calls }) => {
          const pcm = createPcmNormalizer({ sampleRate: rate, startSample: start }), out = []
          const add = (chunks) => { for (const c of chunks) out.push([c.startSample, ...c.samples]); out.push(pcm.nextSample) }
          for (const [at, samples, flush] of calls) {
            add(pcm.push(Int16Array.from(samples), at ?? undefined))
            if (flush) add(pcm.flush())
          }
          add(pcm.flush())
          return out
        })))"""
        done = subprocess.run([NODE, "--input-type=module", "-e", script], cwd=REPO, input=json.dumps(cases),
                              capture_output=True, text=True, timeout=120, check=True)
        for case, expected in zip(cases, json.loads(done.stdout)):
            pcm, out = PcmNormalizer(case["rate"], start_sample=case["start"]), []

            def add(chunks):
                out.extend([chunk.start_sample, *array("h", chunk.pcm)] for chunk in chunks)
                out.append(pcm.next_sample)

            for at, samples, flush in case["calls"]:
                add(pcm.push(array("h", samples).tobytes(), frame_index=at))
                if flush:
                    add(pcm.flush())
            add(pcm.flush())
            self.assertTrue(out == expected, case["rate"])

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
            broken.stdin.write(pcm[:4 * R])
            broken.stdin.flush()
            heard = []
            for line in broken.stdout:  # A host that saw one final, and partials after it, and then lost the process.
                heard.append(line.decode().strip())
                event = json.loads(line)
                if event.get("isFinal"):
                    for at in range(4 * R, 6 * R, 1280):  # In real time, because partials need time between them.
                        broken.stdin.write(pcm[at:at + 1280])
                        broken.stdin.flush()
                        time.sleep(0.04)
                elif event["type"] == "transcript" and event["segmentIndex"]:
                    break
            broken.send_signal(signal.SIGKILL)
            broken.communicate()
            with Journal.open(folder, "note") as journal:
                confirmed = journal.stored.confirmed_sample
            self.assertGreater(confirmed, 0)
            second = start_text(start(), pcm[2 * confirmed:])
        # A host that lives on reads both. What the killed process said and the journal repeats is refused, and nothing else.
        lived = receive(heard + [json.dumps(event) for event in second])
        self.assertEqual((lived["state"], lived["finalText"], lived["end"]), ("completed", "你好 hello 你好", len(pcm) // 2))
        self.assertEqual({(kind, reason) for kind, _, reason in lived["refused"]} - {("input", "stale-or-duplicate")},
                         {("transcript", "stale-or-duplicate")})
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



@unittest.skipIf(NODE is None, "node is required")
class ParityTests(unittest.TestCase):
    def test_pcm_area_mode_python_and_typescript_match_bit_for_bit(self):
        import struct
        from unittest.mock import patch
        import local_voice_runtime.audio as audio_mod

        rng = random.Random(20261230)
        cases = [
            {"rate": 44100, "ch": 2, "f": [1.5, -0.5] * 441},
            {"rate": 48000, "ch": 2, "f": [1.5, -0.5] * 480},
            {"rate": 16000, "ch": 1, "f": [-2.0, 2.0, None, "inf", "-inf"]},
        ]
        rates = (8000, 11025, 16000, 22050, 24000, 32000, 44100, 48000, 96000, 192000)
        for idx in range(120):
            rate = rates[idx % len(rates)]
            ch = (1, 2, 3, 6)[idx % 4]
            frames = rng.randint(1, 97)
            vals = [
                None if rng.random() < 0.02 else round(rng.uniform(-1.8, 1.8), 5)
                for _ in range(frames * ch)
            ]
            cases.append({"rate": rate, "ch": ch, "f": vals})

        script = """
import { readFileSync } from "node:fs"
import { createPcmNormalizer } from "./dist/pcm.js"
const cases = JSON.parse(readFileSync(0, "utf8"))
const out = cases.map(({ rate, ch, f }) => {
  const floats = Float32Array.from(f, (v) => v === null ? NaN : v === "inf" ? Infinity : v === "-inf" ? -Infinity : v)
  const pcm = createPcmNormalizer({ sampleRate: rate, channels: ch, mode: "area" })
  const chunks = [...pcm.push(floats), ...pcm.flush()]
  return chunks.flatMap((c) => [...c.samples])
})
console.log(JSON.stringify(out))
"""
        done = subprocess.run(
            [NODE, "--input-type=module", "-e", script],
            cwd=REPO,
            input=json.dumps(cases),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        ts_results = json.loads(done.stdout)
        backends = [False, True] if audio_mod._np is not None else [False]
        for use_np in backends:
            with patch.object(audio_mod, "_np", audio_mod._np if use_np else None):
                for idx, (case, ts_out) in enumerate(zip(cases, ts_results)):
                    floats = [
                        math.nan if v is None else math.inf if v == "inf" else -math.inf if v == "-inf" else v
                        for v in case["f"]
                    ]
                    raw = struct.pack(f"<{len(floats)}f", *floats)
                    norm = PcmNormalizer(case["rate"], case["ch"], "f32", mode="area")
                    pcm = b"".join(c.pcm for c in norm.push(raw) + norm.flush())
                    py_out = list(struct.unpack(f"<{len(pcm) // 2}h", pcm))
                    self.assertEqual(py_out, ts_out, f"case {idx} use_np={use_np} rate={case['rate']} ch={case['ch']}")

    def test_join_punctuation_python_and_typescript_match_exactly(self):
        from local_voice_runtime.display import join_punctuation

        rng = random.Random(20261230)
        tokens = (
            "增长１０％", "-5%", "+5%", "－５％", "＋５％", "5%", "12:", "05", ":05", "3．", "14", ".14",
            "1,", "200", "use", ".NET", "你好", "，", "。", "左右", "hello", "3个", "３个", "(", ")",
            "（", "）", "“", "”", "‘", "’", "%", "％", "‰", "$100", "￥50", " ", "  ", "", "𠀀", "10", "20", "第3章", "约5倍", "A5",
        )
        cases = [
            ["增长１０％", "-5%"],
            ["12:", "05"],
            ["3．", "14"],
            ["增长１０％", "hello"],
            ["增长１０％", "左右"],
            ["增长１０％", ")"],
            ["你好，", "3个"],
            ["Step 3.", "14 items"],
            ["use", ".NET"],
            ["1,", "200"],
        ] + [[rng.choice(tokens) for _ in range(rng.randint(0, 7))] for _ in range(500)]

        script = """
import { readFileSync } from "node:fs"
import { joinPunctuation } from "./dist/display.js"
const cases = JSON.parse(readFileSync(0, "utf8"))
console.log(JSON.stringify(cases.map((parts) => joinPunctuation(parts))))
"""
        done = subprocess.run(
            [NODE, "--input-type=module", "-e", script],
            cwd=REPO,
            input=json.dumps(cases, ensure_ascii=False),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        ts_results = json.loads(done.stdout)
        for parts, ts_out in zip(cases, ts_results):
            self.assertEqual(join_punctuation(parts), ts_out, repr(parts))


if __name__ == "__main__":
    unittest.main()
