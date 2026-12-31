"""Tests for examples/full_flow.py: end-to-end offline demo, invariants, and unshare -rn zero-network proof."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parent
EXAMPLE = REPO_ROOT / "examples" / "full_flow.py"


class FullFlowExampleTests(unittest.TestCase):
    def _assert_summary(self, data: dict[str, object]) -> None:
        model = data["offline_model"]
        self.assertEqual(model["initial_state"], "missing")
        self.assertEqual(model["activated_state"], "ready")
        self.assertEqual(model["checked"], "sha256")
        self.assertTrue(model["hash_verified"])
        self.assertGreater(model["total_bytes"], 0)

        sess = data["session"]
        self.assertEqual(sess["target"], "notes-doc-1")
        self.assertEqual(sess["switched_screen"], "notes-doc-2")
        self.assertTrue(sess["all_targets_fixed"])
        self.assertGreater(sess["peak_level"], 0.0)
        self.assertLessEqual(sess["peak_level"], 1.0)
        self.assertEqual(sess["headless_attached_views"], 0)
        self.assertEqual(sess["headless_state"], "recording")
        self.assertEqual(sess["view2_initial_commits"], 1)
        self.assertTrue(sess["view2_monotonic_seqs"])
        self.assertEqual(sess["delivered_count"], 2)
        self.assertEqual(
            sess["rec1_speech_commits"],
            [
                "we deployed the alpha beta cluster after local checks",
                "check delta echo pipeline logs before shipping",
            ],
        )
        self.assertEqual(sess["stop_state"], "completed")

        rev = data["review"]
        self.assertEqual(rev["raw_text"], "we deployed the alpha beta cluster after local checks")
        self.assertEqual(rev["reviewed_text"], "we deployed the AlphaBeta cluster after local checks")
        self.assertEqual(rev["undone_text"], "we deployed the alpha beta cluster after local checks")
        self.assertEqual(rev["redone_text"], "we deployed the AlphaBeta cluster after local checks")
        self.assertTrue(rev["undo_restored_exact_raw"])

        prof = data["profile"]
        self.assertEqual(prof["learn_rec1"], ["learned"])
        self.assertEqual(prof["phrases_after_rec1"], [])
        self.assertEqual(prof["learn_rec2"], ["promoted"])
        self.assertIn("DeltaEcho", prof["phrases_after_rec2"])
        self.assertGreaterEqual(prof["review_terms_count"], 1)
        self.assertEqual(prof["rec3_recognized_text"], "verify DeltaEcho pipeline metrics after startup")
        self.assertTrue(prof["rec3_contains_learned_term"])
        self.assertEqual(prof["exported_terms_count"], 1)
        self.assertEqual(prof["terms_after_erase_all"], 0)

    def test_demo_text_output_covers_all_stages(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(EXAMPLE), "--demo"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        out = proc.stdout
        for stage in ("[model   ]", "[session ]", "[headless]", "[reattach]", "[stop    ]", "[review  ]", "[undo    ]", "[profile ]", "[rec-3   ]", "[erase   ]"):
            self.assertIn(stage, out)
        self.assertIn("AlphaBeta", out)
        self.assertIn("DeltaEcho", out)
        self.assertIn("exact_raw=True", out)

    def test_json_output_invariants_and_zero_local_paths(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(EXAMPLE), "--json"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        self.assertNotIn(str(REPO_ROOT), proc.stdout)
        self.assertNotIn("/tmp/", proc.stdout)
        self._assert_summary(json.loads(proc.stdout))

    def test_demo_runs_offline_under_unshare_network_namespace(self) -> None:
        if not sys.platform.startswith("linux"):
            self.skipTest("unshare -rn is Linux-only")
        try:
            probe = subprocess.run(
                ["unshare", "-rn", sys.executable, "-c", "print('ok')"],
                capture_output=True,
                text=True,
            )
        except FileNotFoundError:
            self.skipTest("unshare executable is not installed")
        if probe.returncode != 0:
            self.skipTest(f"unshare -rn unavailable: {probe.stderr.strip()}")

        proc = subprocess.run(
            ["unshare", "-rn", sys.executable, str(EXAMPLE), "--json"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self._assert_summary(json.loads(proc.stdout))


if __name__ == "__main__":
    unittest.main()
