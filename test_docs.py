"""The documents against the code: names, codes, flags, links and the Python samples. Standard library only."""

from __future__ import annotations

from array import array
import ast
import contextlib
import functools
import io
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import typing
import unittest
from unittest.mock import patch
import wave

import local_voice
import local_voice_runtime
from local_voice_runtime import EnergyVad, EngineInfo, Recognition, contracts
from local_voice_runtime.__main__ import _build_parser

ROOT = Path(__file__).resolve().parent
PAGES = [ROOT / name for name in ("README.md", "AGENTS.md", "CHANGELOG.md", "CONTRIBUTING.md", "THIRD_PARTY_NOTICES.md",
                                  "examples/README.md")] + sorted((ROOT / "docs").glob("*.md"))


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def anchors(page: Path) -> set[str]:
    """The fragments that GitHub gives to headings."""
    text = re.sub(r"^```.*?^```", "", page.read_text(encoding="utf-8"), flags=re.M | re.S)
    titles = re.findall(r"^#+ (.+)$", text, re.M)
    return {re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-") for title in titles}


class DocumentTests(unittest.TestCase):
    def missing(self, names, page: str) -> list[str]:
        known = set(re.findall(r"\w+", read(page)))
        return sorted(name for name in names if name not in known)

    def test_the_reference_has_every_public_name(self) -> None:
        tree = ast.parse(read("local_voice.py"))
        clip = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
        clip |= {target.id for node in tree.body if isinstance(node, ast.Assign) for target in node.targets
                 if isinstance(target, ast.Name)}
        clip = {name for name in clip if not name.startswith("_") and hasattr(local_voice, name)} - {"main"}
        types = "".join(read(f"dist/{name}.d.ts") for name in ("index", "pcm", "display", "review", "session", "profile"))
        web = set(re.findall(r"^export (?:declare )?(?:const|function|type) (\w+)", types, re.M))
        self.assertGreater(min(len(clip), len(web), len(local_voice_runtime.__all__)), 40)
        self.assertEqual(self.missing(clip | web | set(local_voice_runtime.__all__), "docs/API.md"), [])

    def test_readme_step_1_runs_in_empty_directory(self) -> None:
        if not (ROOT / ".git").exists() or os.name == "nt":
            self.skipTest("requires a POSIX Git checkout")
        match = re.search(r"^```sh\n(.*?)^```", read("README.md"), re.M | re.S)
        self.assertIsNotNone(match, "README.md must start with a ```sh Quick start block")
        assert match is not None
        script = match.group(1)
        self.assertIn("git clone", script)
        self.assertIn("examples/review_live.py --demo", script)
        env = dict(os.environ)
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = f"url.{ROOT.as_uri()}.insteadOf"
        env["GIT_CONFIG_VALUE_0"] = "https://github.com/phil8-li/open-local-voice-runtime.git"
        env["GIT_ALLOW_PROTOCOL"] = "file"
        with tempfile.TemporaryDirectory() as folder:
            started = time.monotonic()
            proc = subprocess.run(["sh", "-eu"], input=script, text=True, cwd=folder, env=env,
                                  capture_output=True, timeout=60, check=False)
            elapsed = time.monotonic() - started
        self.assertEqual(proc.returncode, 0, f"README Step 1 failed: {proc.stderr}")
        self.assertLess(elapsed, 60.0)
        for token in ("preview", "commit", "review", "Kubernetes", "undo"):
            self.assertIn(token, proc.stdout)

    def test_troubleshooting_has_every_error_code(self) -> None:
        text = read("docs/TROUBLESHOOTING.md")
        codes = typing.get_args(contracts.ErrorCode)
        self.assertEqual([code for code in codes if f"| `{code}` |" not in text], [])

    def test_the_reference_has_every_option_of_the_command(self) -> None:
        text = read("docs/API.md")
        commands = next(action for action in _build_parser()._actions if action.dest == "command").choices
        options = {option for parser in commands.values() for action in parser._actions for option in action.option_strings
                   if option.startswith("--") and option != "--help"}
        self.assertGreater(len(options), 12)
        self.assertEqual(sorted(option for option in options if option not in text), [])

    def test_links_lead_to_a_file_and_a_heading(self) -> None:
        broken = []
        for page in PAGES:
            text = re.sub(r"^\s*```.*?^\s*```", "", page.read_text(encoding="utf-8"), flags=re.M | re.S)
            for link in re.findall(r"\]\(([^)\s]+)\)", text):
                if re.match(r"[a-z]+:", link):
                    continue
                name, _, fragment = link.partition("#")
                target = (page.parent / name).resolve() if name else page
                if not target.exists() or (fragment and fragment not in anchors(target)):
                    broken.append(f"{page.name}: {link}")
        self.assertEqual(broken, [])

    def test_the_python_samples_without_an_engine_run(self) -> None:
        samples = re.findall(r"^```python\n(.*?)^```", read("docs/API.md"), re.M | re.S)
        ran = 0
        for sample in samples:
            compile(sample, "docs/API.md", "exec")
            if "select_engine" in sample or ".wav" in sample:
                continue
            printed = io.StringIO()
            with contextlib.redirect_stdout(printed):
                exec(compile(sample, "docs/API.md", "exec"), {"__name__": "sample"})
            expected = re.findall(r"^\s*print\(.*\)\s+# (.+)$", sample, re.M)
            self.assertEqual(printed.getvalue().split("\n")[:-1], expected)
            ran += 1
        self.assertEqual(ran, 5)

    def test_the_python_samples_with_an_engine_say_when_text_is_missing(self) -> None:
        """They printed one text of three and ended with exit code 0, because nobody looked at the result."""
        class Engine:
            info = EngineInfo("sample")
            fails = False

            def run(self, request):
                if self.fails and 24_000 < request.start_sample < 40_000:
                    raise RuntimeError
                return Recognition("heard" if any(request.pcm) else "")

            def close(self):
                pass

        speech, pause = array("h", [8000, -8000] * 8000).tobytes(), bytes(32_000)
        samples = [sample for page in ("README.md", "docs/API.md")
                   for sample in re.findall(r"^```python\n(.*?)^```", read(page), re.M | re.S)
                   if "LiveSession(select_engine()" in sample]
        self.assertEqual(len(samples), 3)
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        for sample in samples:
            for fails in (False, True):
                with self.subTest(sample=sample[:80], fails=fails), tempfile.TemporaryDirectory() as folder:
                    os.chdir(folder)
                    with wave.open("meeting.wav", "wb") as audio:
                        audio.setparams((1, 2, 16_000, 0, "NONE", ""))
                        audio.writeframes((speech + pause) * 3)
                    out, err = io.StringIO(), io.StringIO()
                    engine = type("Engine", (Engine,), {"fails": fails})
                    with patch.object(local_voice_runtime, "select_engine", lambda: engine, create=True), \
                            patch("local_voice_runtime.vad.select_vad", EnergyVad), \
                            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                        run = functools.partial(exec, compile(sample, "sample", "exec"), {"__name__": "sample"})
                        if fails:
                            with self.assertRaises(SystemExit) as stopped:
                                run()
                            self.assertIn("failed", str(stopped.exception))
                        else:
                            run()
                            self.assertEqual(err.getvalue(), "")
                    os.chdir(here)


if __name__ == "__main__":
    unittest.main()
