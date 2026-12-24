"""One engine, one worker, many sessions. Fake engines only; process tests start real child processes."""
from __future__ import annotations

from functools import partial
import gc
import os
from pathlib import Path
from queue import SimpleQueue
import random
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from local_voice_runtime import EngineError, EngineHost, EngineInfo, Recognition, RecognitionRequest
from local_voice_runtime.host import _ProcessWorker, _never

WAIT = 20


class ScriptEngine:
    """The first byte of the audio is a command, so the same engine works in a child process."""

    info = EngineInfo("script")

    def __init__(self):
        self.thread = threading.get_ident()

    def run(self, request):
        command = request.pcm[:1]
        if command == b"r":
            raise RuntimeError("private text")
        if command == b"h":
            time.sleep(60)
        if command == b"k":
            os.kill(os.getpid(), signal.SIGKILL)
        if command == b"c":  # Runs until it is cancelled.
            while not request.cancelled():
                time.sleep(0.001)
            return Recognition("cut")
        if command == b"l":
            return Recognition(lambda: None)  # Cannot be pickled.
        if command == b"p":
            print("noise", flush=True)
        return Recognition(f"{os.getpid()} {threading.get_ident() == self.thread} {request.start_sample}")

    def close(self):
        pass


def broken_factory():
    raise FileNotFoundError("/private/path")


def dying_factory():
    os._exit(3)


def hung_factory():
    time.sleep(60)


def missing_module():
    raise ModuleNotFoundError("No module named 'mlx_audio'", name="mlx_audio")


class GateEngine:
    """Every run waits for the test."""

    info = EngineInfo("gate")

    def __init__(self, log, gate):
        self.log, self.gate, self.closed = log, gate, False

    def run(self, request):
        self.log.append(request)
        self.gate.acquire()
        return Recognition(str(request.start_sample))

    def close(self):
        self.closed = True


def ask(host, command=b"t", *, final=True, owner="a", start=0):
    answers = SimpleQueue()
    job = host.submit(RecognitionRequest(command + b"\0", start, final), owner=owner, done=answers.put)
    return job, answers


def until(condition, seconds=WAIT):
    end = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > end:
            raise AssertionError("timeout")
        time.sleep(0.001)


class HostCase(unittest.TestCase):
    def host(self, factory=ScriptEngine, **options):
        host = EngineHost(factory, **options)
        self.addCleanup(host.close)
        return host

    def gated(self, **options):
        log, gate = [], threading.Semaphore(0)
        self.addCleanup(gate.release, 1000)
        return self.host(partial(GateEngine, log, gate), warmup=False, **options), log, gate


class ThreadHostTests(HostCase):
    def test_the_factory_loads_once_and_every_run_stays_on_its_thread(self):
        made = []

        def factory():
            made.append(threading.get_ident())
            return ScriptEngine()

        host = self.host(factory)
        infos = SimpleQueue()
        for _ in range(3):
            host.start(infos.put)
        self.assertEqual({infos.get(timeout=WAIT) for _ in range(3)}, {EngineInfo("script")})
        host.start(infos.put)
        self.assertEqual(infos.get_nowait(), EngineInfo("script"))
        for owner in "ab":
            self.assertEqual(ask(host, owner=owner)[1].get(timeout=WAIT).text, f"{os.getpid()} True 0")
        self.assertEqual(len(made), 1)
        self.assertNotEqual(made[0], threading.get_ident())
        self.assertEqual(host.stats()["finals"], 2)

    def test_finals_go_first_and_a_new_partial_replaces_the_old_one(self):
        host, log, gate = self.gated()
        ask(host, start=1)
        until(lambda: log)
        old = ask(host, final=False, start=2)[1]
        ask(host, final=False, start=3, owner="b")
        ask(host, final=False, start=4)
        ask(host, start=5, owner="b")
        ask(host, start=6)
        gate.release(9)
        until(lambda: len(log) == 5)
        self.assertEqual([request.start_sample for request in log], [1, 5, 6, 3, 4])
        self.assertTrue(old.empty())
        self.assertEqual(host.stats()["replaced"], 1)

    def test_a_new_partial_never_drops_a_final(self):
        host, log, gate = self.gated()
        ask(host, start=1)
        until(lambda: log)
        _, final = ask(host, start=2)
        ask(host, final=False, start=3)
        gate.release(3)
        self.assertEqual(final.get(timeout=WAIT).text, "2")
        self.assertEqual(host.stats()["replaced"], 0)

    def test_random_queues_run_in_the_order_of_a_plain_model(self):
        for seed in range(100):
            rng = random.Random(seed)
            host, log, gate = self.gated()
            ask(host, start=0)
            until(lambda: log)
            finals, partials, answers = [], {}, {}
            for n in range(1, 25):
                owner, final = rng.choice("abc"), rng.random() < 0.5
                job, answers[n] = ask(host, owner=owner, final=final, start=n)
                if final:
                    finals.append((n, job))
                else:
                    partials.pop(owner, None)  # The new one goes to the end.
                    partials[owner] = n, job
                if rng.random() < 0.2:
                    n, job = gone = rng.choice([*finals, *partials.values()])
                    host.withdraw(job)
                    finals = [item for item in finals if item != gone]
                    partials = {key: item for key, item in partials.items() if item != gone}
            expected = [n for n, _ in (*finals, *partials.values())]
            gate.release(100)
            for n in expected:
                self.assertEqual(answers[n].get(timeout=WAIT).text, str(n))
            host.close()
            self.assertEqual([request.start_sample for request in log], [0, *expected], seed)
            self.assertTrue(all(answers[n].empty() for n in answers))

    def test_a_waiting_final_stops_a_running_partial(self):
        host, log, gate = self.gated()
        partial_job, answers = ask(host, final=False, start=1)
        until(lambda: log)
        self.assertFalse(log[0].cancelled())
        _, final = ask(host, start=2, owner="b")
        self.assertTrue(log[0].cancelled())
        gate.release(2)
        self.assertEqual(answers.get(timeout=WAIT).detail, "preempted")  # Its text can be cut short.
        self.assertEqual(final.get(timeout=WAIT).text, "2")
        self.assertFalse(log[1].cancelled())

    def test_withdraw_while_queued_and_while_running(self):
        host, log, gate = self.gated()
        running, first = ask(host, start=1)
        until(lambda: log)
        queued, second = ask(host, start=2)
        host.withdraw(queued)
        host.withdraw(running)
        host.withdraw(running)
        self.assertTrue(log[0].cancelled())
        _, third = ask(host, start=3)
        gate.release(2)
        self.assertEqual(third.get(timeout=WAIT).text, "3")
        self.assertTrue(first.empty() and second.empty())
        self.assertEqual([host.stats()[key] for key in ("withdrawn", "late")], [2, 1])

    def test_a_full_queue_refuses_work_but_a_final_takes_the_place_of_a_partial(self):
        host, log, gate = self.gated(max_queue=2)
        ask(host)
        until(lambda: log)
        ask(host, owner="a")
        _, evicted = ask(host, final=False, owner="b")
        with self.assertRaises(EngineError) as raised:
            ask(host, final=False, owner="c")
        self.assertEqual((raised.exception.code, raised.exception.detail), ("engine-stalled", "queue-full"))
        ask(host, owner="c")
        self.assertEqual(evicted.get(timeout=WAIT).detail, "preempted")
        with self.assertRaises(EngineError):
            ask(host, owner="d")

    def test_an_engine_error_is_an_answer_without_its_text(self):
        host = self.host()
        error = ask(host, b"r")[1].get(timeout=WAIT)
        self.assertEqual((error.code, error.detail), ("engine-failed", "RuntimeError"))
        self.assertNotIn("private", str(error))
        self.assertIsInstance(ask(host)[1].get(timeout=WAIT), Recognition)

    def test_a_stalled_call_blocks_new_work_until_it_returns(self):
        host, log, gate = self.gated(timeout_s=1)  # The third call must fit on a busy machine.
        _, first = ask(host, start=1)
        until(lambda: log)
        _, second = ask(host, start=2)
        self.assertEqual(first.get(timeout=WAIT).code, "engine-timeout")
        self.assertEqual(second.get(timeout=WAIT).code, "engine-stalled")
        self.assertTrue(log[0].cancelled())
        with self.assertRaises(EngineError) as raised:
            ask(host)
        self.assertEqual(raised.exception.code, "engine-stalled")
        gate.release(2)
        until(lambda: host.stats()["state"] == "ready")
        self.assertEqual(ask(host, start=3)[1].get(timeout=WAIT).text, "3")  # Not the late value.
        self.assertTrue(first.empty())
        self.assertEqual([host.stats()[key] for key in ("timeouts", "late")], [1, 1])

    def test_a_finished_job_frees_its_audio_without_the_garbage_collector(self):
        host = self.host()
        gc.disable()
        self.addCleanup(gc.enable)
        for command in (b"t", b"r"):
            audio = command * 1000
            before = sys.getrefcount(audio)
            answers = SimpleQueue()
            host.submit(RecognitionRequest(audio, 0, True), owner=1, done=answers.put)
            answers.get(timeout=WAIT)
            answers = None
            ask(host)[1].get(timeout=WAIT)  # The host has let go of the job before this one.
            until(lambda: sys.getrefcount(audio) == before, 5)

    def test_a_failed_load_can_be_tried_again(self):
        tries = []

        def factory():
            tries.append(1)
            if len(tries) < 3:
                return missing_module()
            return ScriptEngine()

        host = self.host(factory)
        answers = SimpleQueue()
        for _ in range(2):
            host.start(answers.put)
            error = answers.get(timeout=WAIT)
            self.assertEqual((error.code, error.hint), ("engine-unavailable", "Install the Python module mlx_audio"))
            with self.assertRaises(EngineError):
                ask(host)
        host.start(answers.put)
        self.assertEqual(answers.get(timeout=WAIT), EngineInfo("script"))
        self.assertIsInstance(ask(host)[1].get(timeout=WAIT), Recognition)

    def test_a_load_error_does_not_show_a_path(self):
        answers = SimpleQueue()
        self.host(broken_factory).start(answers.put)
        error = answers.get(timeout=WAIT)
        self.assertEqual((error.code, error.detail), ("engine-unavailable", "FileNotFoundError"))

    def test_wrong_engine_values_and_a_broken_callback_do_not_stop_the_host(self):
        class Wrong(ScriptEngine):
            def run(self, request):
                return "text"

        host = self.host(Wrong)
        host.submit(RecognitionRequest(b"t\0", 0, True), owner=1, done=lambda _: 1 / 0)
        self.assertEqual(ask(host)[1].get(timeout=WAIT).detail, "invalid-result")
        self.assertEqual(host.stats()["callback_errors"], 1)

        class NoInfo(ScriptEngine):
            info = None

        answers = SimpleQueue()
        self.host(NoInfo).start(answers.put)
        self.assertEqual(answers.get(timeout=WAIT).detail, "invalid-info")

    def test_close_answers_everyone_and_ends_the_threads(self):
        before = threading.active_count()
        host, log, gate = self.gated()
        _, running = ask(host)
        until(lambda: log)
        _, queued = ask(host)
        gate.release()
        host.close()
        self.assertEqual(threading.active_count(), before)
        self.assertEqual(queued.get(timeout=WAIT).code, "engine-unavailable")
        self.assertFalse(running.empty())
        with self.assertRaises(EngineError):
            ask(host)
        host.close()
        never_started = EngineHost(ScriptEngine)
        never_started.close()
        answers = SimpleQueue()
        never_started.start(answers.put)
        self.assertEqual(answers.get_nowait().detail, "closed")

    def test_invalid_settings(self):
        for options in ({"isolation": "fork"}, {"timeout_s": 0}, {"max_queue": 0}, {"max_restarts": -1}):
            with self.subTest(options), self.assertRaises(ValueError):
                EngineHost(ScriptEngine, **options)
        with self.assertRaises(ValueError):
            EngineHost(None)
        with self.assertRaises(ValueError):
            self.host().close(float("nan"))
        self.host().close(float("inf"))

    def test_two_owners_share_one_engine_fairly(self):
        host, log, gate = self.gated()
        answers = {name: [ask(host, owner=name, start=n)[1] for n in range(20)] for name in "ab"}
        gate.release(100)
        for name in "ab":
            self.assertEqual([q.get(timeout=WAIT).text for q in answers[name]], [str(n) for n in range(20)])
        self.assertEqual(host.stats()["finals"], 40)


@unittest.skipIf(sys.platform == "win32", "The commands use POSIX signals")
class ProcessHostTests(HostCase):
    def process_host(self, factory=ScriptEngine, **options):
        return self.host(factory, isolation="process", **options)

    def test_runs_in_another_process_and_cannot_write_into_the_output(self):
        host = self.process_host()
        text = ask(host, b"p")[1].get(timeout=WAIT).text
        pid, same_thread, _ = text.split()
        self.assertNotEqual(int(pid), os.getpid())
        self.assertEqual(same_thread, "True")

    def test_a_killed_child_fails_one_job_and_a_new_child_serves_the_next(self):
        host = self.process_host()
        first = ask(host)[1].get(timeout=WAIT).text.split()[0]
        _, crash = ask(host, b"k")
        _, after = ask(host)
        error = crash.get(timeout=WAIT)
        self.assertEqual((error.code, error.detail), ("engine-failed", "process-died"))
        second = after.get(timeout=WAIT).text.split()[0]
        self.assertNotEqual(first, second)
        os.kill(int(second), signal.SIGKILL)  # Between two requests: no job is lost.
        until(lambda: not host._worker.alive())
        third = ask(host)[1].get(timeout=WAIT).text.split()[0]
        self.assertNotEqual(second, third)
        self.assertEqual(host.stats()["restarts"], 2)

    def test_a_crash_frees_the_audio_without_the_garbage_collector(self):
        host = self.process_host()
        ask(host)[1].get(timeout=WAIT)
        gc.disable()
        self.addCleanup(gc.enable)
        audio = b"k" * 200_000
        before = sys.getrefcount(audio)
        host.submit(RecognitionRequest(audio, 0, True), owner=1, done=lambda _: None)
        ask(host)[1].get(timeout=WAIT)
        until(lambda: sys.getrefcount(audio) == before, 5)

    def test_a_hung_call_is_killed_at_the_deadline(self):
        host = self.process_host(timeout_s=0.3)
        self.assertEqual(ask(host, b"h")[1].get(timeout=WAIT).code, "engine-timeout")
        self.assertIsInstance(ask(host)[1].get(timeout=WAIT), Recognition)

    def test_the_restart_limit_ends_in_engine_unavailable(self):
        host = self.process_host(max_restarts=1)
        for _ in range(2):
            self.assertEqual(ask(host, b"k")[1].get(timeout=WAIT).code, "engine-failed")
        until(lambda: host.stats()["state"] == "failed")
        with self.assertRaises(EngineError) as raised:
            ask(host)
        self.assertEqual((raised.exception.code, raised.exception.detail), ("engine-unavailable", "restart-limit"))
        answers = SimpleQueue()
        host.start(answers.put)
        self.assertEqual(answers.get_nowait().detail, "restart-limit")
        with patch("local_voice_runtime.host.RESTART_WINDOW_S", 0):
            host.start(answers.put)
            self.assertEqual(answers.get(timeout=WAIT), EngineInfo("script"))

    def test_withdraw_and_a_waiting_final_reach_the_child(self):
        host = self.process_host()
        job, answers = ask(host, b"c")
        until(lambda: host.stats()["queued"] == 0)
        host.withdraw(job)
        self.assertIsInstance(ask(host)[1].get(timeout=WAIT), Recognition)
        self.assertTrue(answers.empty())
        _, stopped = ask(host, b"c", final=False)
        until(lambda: host.stats()["queued"] == 0)
        self.assertIsInstance(ask(host)[1].get(timeout=WAIT), Recognition)
        self.assertEqual(stopped.get(timeout=WAIT).detail, "preempted")

    def test_withdraw_at_random_moments_never_hits_another_job(self):
        host = self.process_host()
        ask(host)[1].get(timeout=WAIT)
        for n in range(200):
            job, _ = ask(host, b"c", start=1)
            for _ in range(n % 7):
                time.sleep(0)
            host.withdraw(job)
            self.assertEqual(ask(host, start=n)[1].get(timeout=WAIT).text.split()[2], str(n))

    def test_a_late_withdrawal_of_an_earlier_job_does_not_revive_a_later_one(self):
        worker = _ProcessWorker(ScriptEngine, False)
        self.addCleanup(worker.kill)
        request = RecognitionRequest(b"c\0", 0, cancelled=_never)  # Runs until it is cancelled.
        for message in ((2, request), 2, 1):  # They wait in the pipe while the engine loads, so the child reads them together.
            worker._connection.send(message)
        self.assertEqual(worker.load(), EngineInfo("script"))
        self.assertTrue(worker._connection.poll(WAIT), "still running")
        self.assertEqual(worker._connection.recv(), Recognition("cut"))

    def test_ctrl_c_during_its_start_does_not_end_the_child(self):
        """A terminal sends it to the child too. It died while Python started there, and all speech so far was lost."""
        before = signal.pthread_sigmask(signal.SIG_BLOCK, ())
        for pause in (0, 0.03, 0.1):
            worker = _ProcessWorker(ScriptEngine, False)
            self.addCleanup(worker.kill)
            time.sleep(pause)
            os.kill(worker._process.pid, signal.SIGINT)
            self.assertEqual(worker.load(), EngineInfo("script"), f"after {pause} s")
        self.assertEqual(signal.pthread_sigmask(signal.SIG_BLOCK, ()), before)

    def test_a_result_that_cannot_be_pickled_is_a_failure(self):
        host = self.process_host()
        self.assertEqual(ask(host, b"l")[1].get(timeout=WAIT).code, "engine-failed")
        self.assertIsInstance(ask(host)[1].get(timeout=WAIT), Recognition)

    def test_load_failures_have_a_reason(self):
        for factory, detail in ((broken_factory, "FileNotFoundError"), (dying_factory, "process-died")):
            answers = SimpleQueue()
            self.process_host(factory).start(answers.put)
            error = answers.get(timeout=WAIT)
            self.assertEqual((error.code, error.detail), ("engine-unavailable", detail))
        answers = SimpleQueue()
        self.process_host(lambda: ScriptEngine()).start(answers.put)
        error = answers.get(timeout=WAIT)
        self.assertEqual(error.code, "engine-unavailable")
        self.assertIn("pickle", error.hint)

    def test_a_killed_host_process_takes_a_hung_engine_with_it(self):
        code = (
            "import time, test_engine_host as t\n"
            "if __name__ == '__main__':\n"
            "    host = t.EngineHost(t.ScriptEngine, isolation='process')\n"
            "    print(t.ask(host)[1].get(timeout=t.WAIT).text.split()[0], flush=True)\n"
            "    t.ask(host, b'h'); time.sleep(60)\n"
        )
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder, "host.py")
            script.write_text(code)
            environment = {**os.environ, "PYTHONPATH": str(Path(__file__).parent)}
            with subprocess.Popen([sys.executable, script], stdout=subprocess.PIPE, env=environment) as parent:
                engine = int(parent.stdout.readline())
                time.sleep(0.05)
                parent.kill()
            self.assert_gone(engine)

    def test_close_kills_a_child_that_started_after_the_close_began(self):
        started, closing = SimpleQueue(), threading.Event()

        class Slow(_ProcessWorker):
            def __init__(self, *arguments):
                super().__init__(*arguments)
                started.put(self._process.pid)
                closing.wait(WAIT)

        with patch("local_voice_runtime.host._ProcessWorker", Slow):
            for moment in ("while close waits", "after close returned"):
                with self.subTest(moment):
                    closing.clear()
                    host, answers = self.process_host(hung_factory), SimpleQueue()
                    host.start(answers.put)
                    pid = started.get(timeout=WAIT)
                    if moment == "while close waits":
                        threading.Timer(0.05, closing.set).start()
                        host.close(0.5)
                    else:
                        host.close(0)
                        closing.set()
                    self.assertEqual(answers.get(timeout=WAIT).detail, "closed")
                    self.assert_gone(pid)
                    host._thread.join(WAIT)
                    self.assertFalse(host._thread.is_alive())

    def assert_gone(self, pid):
        with self.assertRaises(ProcessLookupError):
            for _ in range(2000):
                os.kill(pid, 0)
                time.sleep(0.005)

    def test_close_kills_a_call_that_ignores_its_flag(self):
        host = self.process_host()
        pid = int(ask(host)[1].get(timeout=WAIT).text.split()[0])
        ask(host, b"h")
        until(lambda: host.stats()["queued"] == 0)
        host.close(0.1)
        self.assert_gone(pid)


if __name__ == "__main__":
    unittest.main()
