"""Verify v0.4 guide samples (SESSIONS.md, PROFILES.md, MODELS.md) and lazy package import isolation."""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parent


class V04DocsAndLazyImportTests(unittest.TestCase):
    def test_v04_guide_python_samples_execute_cleanly(self) -> None:
        ran = 0
        for rel in ("docs/SESSIONS.md", "docs/PROFILES.md", "docs/MODELS.md"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            samples = re.findall(r"^```python\n(.*?)^```", text, re.M | re.S)
            self.assertGreaterEqual(len(samples), 1, rel)
            for idx, sample in enumerate(samples):
                with self.subTest(doc=rel, sample=idx):
                    exec(compile(sample, rel, "exec"), {"__name__": "__main__"})
                    ran += 1
        self.assertEqual(ran, 3)

    def test_importing_package_stays_lazy_for_v04_modules(self) -> None:
        script = (
            "import json, sys, local_voice_runtime; "
            "loaded = [m for m in ("
            "'local_voice_runtime.session', 'local_voice_runtime.profile', "
            "'local_voice_runtime.evidence', 'local_voice_runtime.models', "
            "'local_voice_runtime.sherpa_onnx', 'sherpa_onnx', 'faster_whisper', 'onnxruntime'"
            ") if m in sys.modules]; "
            "print(json.dumps(loaded))"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(json.loads(proc.stdout), [])

    def test_all_public_lazy_exports_load_without_a_model(self) -> None:
        import local_voice_runtime

        for name in local_voice_runtime.__all__:
            with self.subTest(name=name):
                self.assertIsNotNone(getattr(local_voice_runtime, name))


if __name__ == "__main__":
    unittest.main()
