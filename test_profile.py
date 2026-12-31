"""Tests for local_voice_runtime.profile: sound gate, promotion, undo, phrase ranking, storage, privacy, and TS parity."""

from __future__ import annotations

import json
import os
from pathlib import Path
import random
import stat
import subprocess
import sys
import tempfile
import traceback
import unittest
from unittest.mock import patch

from local_voice_runtime.profile import (
    DisplayHints,
    FileProfileStore,
    MAX_CONTEXT_WORDS,
    MAX_PHRASES,
    MAX_PHRASE_CHARS,
    MAX_PROFILE_TERMS,
    ProfileTerm,
    TermProfile,
    are_similar_sounding,
    sound_key,
)
from local_voice_runtime.review import ReviewRequest, glossary_reviewer, validate_review

REPO_ROOT = Path(__file__).resolve().parent
PARITY_FIXTURE = REPO_ROOT / "fixtures" / "profile-parity.json"


def _node_bin() -> str | None:
    nvm_node = Path.home() / ".nvm" / "versions" / "node" / "v24.23.0" / "bin" / "node"
    if nvm_node.is_file():
        return str(nvm_node)
    return "node"


def _run_parity_case(case: dict[str, object]) -> tuple[TermProfile, list[object]]:
    profile = TermProfile(str(case["profileId"]))
    step_checks: list[object] = []
    for step in case["steps"]:  # type: ignore[attr-defined]
        action = step["do"]
        if action == "learn":
            got = list(
                profile.learn(
                    step["recordingId"],
                    step["recognized"],
                    step["edited"],
                    now=step["now"],
                )
            )
            step_checks.append(("learn", got, step["returns"]))
        elif action == "add":
            profile.add(step["target"], step.get("source"), now=step["now"])
        elif action == "remove":
            profile.remove(step["target"], step.get("source"))
        elif action == "undo":
            res = profile.undo(step["source"], step["target"])
            step_checks.append(("undo", res, step))
        elif action == "seen":
            profile.seen(step["text"])
        elif action == "phrases":
            got = list(profile.phrases(context=step.get("context", ""), now=step["now"]))
            step_checks.append(("phrases", got, step["returns"]))
        elif action == "observeFormat":
            profile.observe_format(step["recordingId"], step["key"], step["value"])
        elif action == "eraseAll":
            profile.erase_all()
        else:
            raise AssertionError(f"Unknown parity step: {action}")
    return profile, step_checks


class ParityFixtureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = json.loads(PARITY_FIXTURE.read_text(encoding="utf-8"))

    def test_sound_gate_vectors(self) -> None:
        for item in self.fixture["similar"]:
            src, tgt = item["source"], item["target"]
            with self.subTest(source=src, target=tgt):
                self.assertEqual([sound_key(src), sound_key(tgt)], item["keys"])
                self.assertEqual(are_similar_sounding(src, tgt), item["accepted"])

    def test_shared_profile_cases(self) -> None:
        for case in self.fixture["cases"]:
            with self.subTest(case=case["id"]):
                profile, checks = _run_parity_case(case)
                for kind, got, expected in checks:
                    if kind == "undo":
                        self.assertIsNotNone(got)
                        self.assertEqual(got.status, expected["expectStatus"])
                        self.assertEqual(got.confirmations, expected["expectConfirmations"])
                        self.assertEqual(got.undone, expected["expectUndone"])
                    else:
                        self.assertEqual(got, expected)

                if "export" in case:
                    self.assertEqual(json.loads(profile.export()), case["export"])
                if "phrases" in case:
                    p = case["phrases"]
                    self.assertEqual(
                        list(profile.phrases(context=p["context"], now=p["now"])),
                        p["returns"],
                    )
                if "reviewTerms" in case:
                    self.assertEqual(
                        [[t.source, t.target] for t in profile.review_terms()],
                        case["reviewTerms"],
                    )
                if "evidenceTargets" in case:
                    self.assertEqual(
                        [t.target for t in profile.evidence_terms()],
                        case["evidenceTargets"],
                    )
                if "displayHints" in case:
                    hints = profile.display_hints()
                    self.assertEqual(
                        {
                            "numberStyle": hints.number_style,
                            "punctuationStyle": hints.punctuation_style,
                            "pauseParagraphs": hints.pause_paragraphs,
                        },
                        case["displayHints"],
                    )


class ProfileBehaviorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_phrase_ranking_enforces_64_items_and_1024_char_budget_and_skips_oversized(self) -> None:
        profile = TermProfile("budget-prof")
        # Add 70 short manual terms -> capped at 64
        for i in range(70):
            profile.add(f"Term{i:03d}", None, now=100 + i)
        phrases = profile.phrases(now=500)
        self.assertEqual(len(phrases), MAX_PHRASES)
        self.assertLessEqual(sum(len(p) for p in phrases), MAX_PHRASE_CHARS)
        # Newest come first
        self.assertEqual(phrases[0], "Term069")

        # Char budget test: 20 terms of 60 chars (= 1200 > 1024) + 1 short 10-char term (oldest)
        p2 = TermProfile("char-budget")
        p2.add("ShortTermX", None, now=1)  # 10 chars, oldest
        for i in range(20):
            p2.add(f"LongTermName{i:02d}" + ("x" * 46), None, now=100 + i)  # 60 chars each
        res = p2.phrases(now=500)
        # 17 * 60 = 1020 chars fit, then 60-char items are skipped, and ShortTermX (10 chars) doesn't fit (1030 > 1024)
        self.assertLessEqual(sum(len(x) for x in res), MAX_PHRASE_CHARS)
        self.assertEqual(len(res), 17)

        # Now add a 4-char term that fits in the remaining 4 chars (1020 + 4 = 1024) -> MUST be included!
        p2.add("Tiny", None, now=2)
        res2 = p2.phrases(now=500)
        self.assertIn("Tiny", res2)
        self.assertEqual(sum(len(x) for x in res2), MAX_PHRASE_CHARS)

    def test_track_context_opt_out_stores_no_context_words(self) -> None:
        store = FileProfileStore(self.tmp / "ctx_scrub_store")
        p_on = TermProfile("ctx-user", store=store, track_context=True)
        p_on.learn("r1", "deploy alpha beta cluster", "deploy AlphaBeta cluster", now=100)
        p_on.learn("r2", "check alpha beta logs", "check AlphaBeta logs", now=200)
        self.assertTrue(p_on.list()[0].context)

        # Reloading with track_context=False scrubs context BOTH in memory and on disk!
        p_off = TermProfile("ctx-user", store=store, track_context=False)
        self.assertEqual(p_off.list()[0].context, ())
        raw_on_disk = json.loads(store.load("ctx-user") or "{}")
        self.assertEqual(raw_on_disk["terms"][0]["context"], [])

        # Importing an export with context into a track_context=False profile also scrubs it
        p_off2 = TermProfile("ctx-user", track_context=False)
        p_off2.import_(p_on.export(), replace=True)
        self.assertEqual(p_off2.list()[0].context, ())

    def test_import_rejects_multiword_context_and_respects_seen_downgrade(self) -> None:
        p = TermProfile("ctx-valid")
        p.add("RoadMap", "road map", now=100)
        stale_export = p.export()
        self.assertEqual(p.list()[0].mode, "always")

        # Multi-word sentence as a context item MUST be rejected
        bad_ctx = json.loads(stale_export)
        bad_ctx["terms"][0]["context"] = ["a whole sentence"]
        with self.assertRaises(ValueError):
            p.import_(json.dumps(bad_ctx), replace=True)

        # After seen('road map'), reimporting stale 'always' export MUST stay 'evidence'
        p.seen("we checked the road map together")
        self.assertEqual(p.list()[0].mode, "evidence")
        p.import_(stale_export, replace=True)
        self.assertEqual(p.list()[0].mode, "evidence")
        self.assertEqual(p.review_terms(), ())

    def test_hidden_and_surrogate_characters_rejected_cleanly(self) -> None:
        p = TermProfile("hidden-check")
        for bad_target in ("RoadMap\u200b", "RoadMap\ufeff", "RoadMap\ud800"):
            self.assertFalse(are_similar_sounding("road map", bad_target))
            self.assertEqual(p.learn("r1", "road map", bad_target, now=100), ("protected",))
            with self.assertRaises(ValueError):
                p.add(bad_target, None, now=100)

        # Invalid recording_id / profile_id with surrogate raises clean ValueError without raw leak
        secret = "secret_surrogate_id_\ud800_xyz"
        with self.assertRaises(ValueError) as ctx1:
            TermProfile(secret)
        self.assertNotIn("secret_surrogate_id", str(ctx1.exception))
        with self.assertRaises(ValueError) as ctx2:
            p.learn(secret, "road map", "RoadMap", now=100)
        self.assertNotIn("secret_surrogate_id", str(ctx2.exception))

    def test_review_terms_integrates_with_glossary_reviewer_and_protects_single_words(self) -> None:
        p = TermProfile("rev-int")
        p.learn("r1", "deploy alpha beta cluster", "deploy AlphaBeta cluster", now=10)
        p.learn("r2", "check alpha beta node", "check AlphaBeta node", now=20)
        # Single-word pair stays evidence-only
        p.learn("r1", "open the fail carefully", "open the file carefully", now=30)
        p.learn("r2", "save the fail carefully", "save the file carefully", now=40)

        reviewer = glossary_reviewer(p.review_terms())
        text = "the build will fail on alpha beta"
        out = validate_review(text, reviewer(ReviewRequest(text)))
        # 'alpha beta' is fixed; ordinary word 'fail' is NOT damaged!
        self.assertEqual(out.text, "the build will fail on AlphaBeta")

    def test_max_1000_terms_evicts_candidates_then_suppressed_never_active(self) -> None:
        p = TermProfile("cap-prof")
        for i in range(MAX_PROFILE_TERMS - 1):
            p.add(f"Active{i:04d}", None, now=1000 + i)
        # Add 1 candidate (oldest)
        r = p.learn("r1", "run alpha beta now", "run AlphaBeta now", now=50)
        self.assertEqual(r, ("learned",))
        self.assertEqual(len(p.list()), MAX_PROFILE_TERMS)

        # Adding another term evicts the candidate
        p.add("ActiveLast", None, now=5000)
        self.assertEqual(len(p.list()), MAX_PROFILE_TERMS)
        self.assertNotIn("AlphaBeta", {t.target for t in p.list()})

        # Now all 1,000 are active -> learn returns ("full",) and never evicts active!
        full = p.learn("r1", "run delta echo now", "run DeltaEcho now", now=6000)
        self.assertEqual(full, ("full",))
        self.assertEqual(len(p.list()), MAX_PROFILE_TERMS)

    def test_export_import_profile_isolation_and_atomic_rejection(self) -> None:
        p1 = TermProfile("user-a")
        p1.add("AlphaBeta", "alpha beta", now=100)
        p1.observe_format("r1", "number_style", "digits")
        p1.observe_format("r2", "number_style", "digits")
        exported = p1.export()

        # Different profile_id MUST refuse import (strict per-profile isolation)
        p2 = TermProfile("user-b")
        with self.assertRaises(ValueError):
            p2.import_(exported)
        self.assertEqual(p2.list(), ())
        self.assertEqual(p2.display_hints(), DisplayHints())

        # Same profile_id round-trips cleanly
        p1_copy = TermProfile("user-a")
        count = p1_copy.import_(exported, replace=True)
        self.assertEqual(count, 1)
        self.assertEqual(p1_copy.export(), exported)

        # If ANY term in import violates protected rules, refuse the WHOLE file without partial state!
        bad_payload = json.loads(exported)
        bad_payload["terms"].append(
            {
                "confirmations": 2,
                "context": [],
                "lastUsed": 200,
                "manual": False,
                "mode": "evidence",
                "source": "won",
                "status": "active",
                "target": "one",
                "undone": 0,
            }
        )
        p1_existing = TermProfile("user-a")
        p1_existing.add("KeepMe", None, now=50)
        before = p1_existing.export()
        with self.assertRaises(ValueError):
            p1_existing.import_(json.dumps(bad_payload), replace=True)
        self.assertEqual(p1_existing.export(), before)

    def test_file_profile_store_permissions_isolation_persistence_and_erase(self) -> None:
        store_dir = self.tmp / "secret_profile_store_dir"
        store = FileProfileStore(store_dir)
        self.assertNotIn("secret_profile_store_dir", repr(store))

        p_a = TermProfile("profile-alpha", store=store)
        p_b = TermProfile("profile-beta", store=store)
        p_a.add("AlphaBeta", "alpha beta", now=100)
        p_a.observe_format("r1", "punctuation_style", "light")
        p_a.observe_format("r2", "punctuation_style", "light")
        p_b.add("DeltaEcho", "delta echo", now=200)

        # Files use SHA-256 filenames, mode 0600, dir 0700; profile IDs never appear in filenames
        files = list(store_dir.iterdir())
        self.assertEqual(len(files), 2)
        for f in files:
            self.assertNotIn("profile-alpha", f.name)
            self.assertNotIn("profile-beta", f.name)
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        if sys.platform != "win32":
            self.assertEqual(stat.S_IMODE(store_dir.stat().st_mode), 0o700)

        # Reload verifies exact persistence and zero leakage across profiles
        p_a2 = TermProfile("profile-alpha", store=store)
        p_b2 = TermProfile("profile-beta", store=store)
        self.assertEqual([t.target for t in p_a2.list()], ["AlphaBeta"])
        self.assertEqual(p_a2.display_hints().punctuation_style, "light")
        self.assertEqual([t.target for t in p_b2.list()], ["DeltaEcho"])
        self.assertIsNone(p_b2.display_hints().punctuation_style)

        # erase_all removes file completely and leaves p_b intact
        p_a2.erase_all()
        self.assertEqual(len(list(store_dir.iterdir())), 1)
        p_a3 = TermProfile("profile-alpha", store=store)
        self.assertEqual(p_a3.list(), ())
        self.assertEqual(p_a3.display_hints(), DisplayHints())
        self.assertEqual([t.target for t in TermProfile("profile-beta", store=store).list()], ["DeltaEcho"])

        # FileProfileStore refuses symlinks and never leaks local paths in formatted exceptions
        if sys.platform != "win32":
            outside = self.tmp / "outside_profile.json"
            outside.write_text("{}", encoding="utf-8")
            sym_path = store._path("symlink-prof")
            sym_path.symlink_to(outside)
            with self.assertRaises(ValueError) as ctx:
                store.load("symlink-prof")
            formatted = "".join(traceback.format_exception(type(ctx.exception), ctx.exception, ctx.exception.__traceback__))
            self.assertNotIn("secret_profile_store_dir", formatted)
            self.assertNotIn(str(self.tmp), formatted)

        with patch("os.open", side_effect=OSError(13, "denied", str(store_dir / "leak"))):
            with self.assertRaises(OSError) as ctx2:
                store.save("io-err-prof", "{}")
            formatted2 = "".join(traceback.format_exception(type(ctx2.exception), ctx2.exception, ctx2.exception.__traceback__))
            self.assertNotIn("secret_profile_store_dir", formatted2)
            self.assertNotIn(str(self.tmp), formatted2)

        # FileProfileStore.erase propagates real temp-cleanup I/O error instead of silently ignoring
        tmp_leftover = store_dir / f".{store._profile_digest('erase-err')}+abc.tmp"
        tmp_leftover.write_text("{}", encoding="utf-8")
        with patch.object(Path, "unlink", side_effect=OSError(5, "io error")):
            with self.assertRaises(OSError):
                store.erase("erase-err")
        tmp_leftover.unlink()

        # Missing gb2312 codec falls back gracefully instead of crashing with LookupError
        import local_voice_runtime.profile as prof_mod

        class _NoCodecStr(str):
            def encode(self, *args: object, **kwargs: object) -> bytes:
                raise LookupError("unknown encoding: gb2312")

        self.assertIsNone(prof_mod._gb2312_pinyin(_NoCodecStr("数")))

    def test_profile_module_imports_no_engines_or_network_modules(self) -> None:
        code = (
            "import json, sys; "
            f"sys.path.insert(0, {str(REPO_ROOT)!r}); "
            "import local_voice_runtime.profile as p; "
            "prof = p.TermProfile('check'); "
            "forbidden = [name for name in ("
            "'local_voice_runtime.engines', 'local_voice_runtime.live', "
            "'local_voice_runtime.host', 'local_voice_runtime.vad', "
            "'socket', 'urllib', 'urllib.request', 'http', 'http.client', 'ssl'"
            ") if name in sys.modules]; "
            "print(json.dumps({'forbidden': forbidden, 'count': len(prof.list())}))"
        )
        out = subprocess.check_output([sys.executable, "-c", code], text=True)
        data = json.loads(out)
        self.assertEqual(data["forbidden"], [])
        self.assertEqual(data["count"], 0)

    def test_privacy_no_terms_or_paths_in_repr(self) -> None:
        p = TermProfile("secret-profile-id-xyz")
        term = p.add("SecretTargetWord", "secret target word", now=100)
        for rendered in (repr(p), repr(term)):
            self.assertNotIn("SecretTargetWord", rendered)
            self.assertNotIn("secret target word", rendered)
            self.assertNotIn("secret-profile-id-xyz", rendered)

    def test_random_250_edit_sequences_match_typescript_identically(self) -> None:
        node = _node_bin()
        if node is None or not (REPO_ROOT / "dist" / "profile.js").is_file():
            self.skipTest("Node or dist/profile.js unavailable")

        rng = random.Random(20260410)
        vocab = [
            ("alpha beta", "AlphaBeta"),
            ("delta echo", "DeltaEcho"),
            ("hyper graph", "HyperGraph"),
            ("vector store", "VectorStore"),
            ("fail", "file"),
            ("数剧库", "数据库"),
            ("扑 request", "pull request"),
            ("apple", "banana"),
            ("won", "one"),
            ("can", "can't"),
        ]
        carriers = [
            ("deploy ", " on cluster"),
            ("check ", " in pipeline"),
            ("update ", " table now"),
            ("测试 ", " 系统"),
        ]
        ops: list[dict[str, object]] = []
        py_prof = TermProfile("rand-parity")
        py_results: list[object] = []

        for step in range(250):
            now = 1000 + step * 10
            kind = rng.choices(["learn", "undo", "add", "remove", "seen", "phrases", "format"], weights=[45, 12, 10, 8, 8, 10, 7])[0]
            if kind == "learn":
                src, tgt = rng.choice(vocab)
                pre, post = rng.choice(carriers)
                rec_id = f"r{rng.randint(1, 5)}"
                rec = pre + src + post
                ed = pre + tgt + post
                res = list(py_prof.learn(rec_id, rec, ed, now=now))
                ops.append({"do": "learn", "recordingId": rec_id, "recognized": rec, "edited": ed, "now": now})
                py_results.append(res)
            elif kind == "undo":
                src, tgt = rng.choice(vocab)
                u = py_prof.undo(src, tgt)
                ops.append({"do": "undo", "source": src, "target": tgt})
                py_results.append(None if u is None else [u.status, u.confirmations, u.undone])
            elif kind == "add":
                tgt = f"Custom{rng.randint(1, 6)}"
                py_prof.add(tgt, None, now=now)
                ops.append({"do": "add", "target": tgt, "source": None, "now": now})
                py_results.append("ok")
            elif kind == "remove":
                tgt = f"Custom{rng.randint(1, 6)}"
                removed = py_prof.remove(tgt, None)
                ops.append({"do": "remove", "target": tgt, "source": None})
                py_results.append(removed)
            elif kind == "seen":
                src, _ = rng.choice(vocab[:7])
                txt = f"normal prose with {src} inside"
                py_prof.seen(txt)
                ops.append({"do": "seen", "text": txt})
                py_results.append("ok")
            elif kind == "phrases":
                ctx = rng.choice(["", "cluster deploy", "pipeline table", "系统"])
                ph = list(py_prof.phrases(context=ctx, now=now))
                ops.append({"do": "phrases", "context": ctx, "now": now})
                py_results.append(ph)
            else:
                rec_id = f"r{rng.randint(1, 4)}"
                key, val = rng.choice(
                    [
                        ("numberStyle", "digits"),
                        ("numberStyle", "words"),
                        ("punctuationStyle", "full"),
                        ("punctuationStyle", "light"),
                        ("pauseParagraphs", True),
                        ("pauseParagraphs", False),
                    ]
                )
                py_prof.observe_format(rec_id, key, val)
                ops.append({"do": "format", "recordingId": rec_id, "key": key, "value": val})
                py_results.append("ok")

        py_export = py_prof.export()
        py_review = [[t.source, t.target] for t in py_prof.review_terms()]

        js = """
import { readFileSync } from "node:fs";
import { createTermProfile } from "./dist/profile.js";
const ops = JSON.parse(readFileSync(0, "utf8"));
const p = createTermProfile("rand-parity");
const results = [];
for (const op of ops) {
  if (op.do === "learn") results.push(p.learn(op.recordingId, op.recognized, op.edited, { now: op.now }));
  else if (op.do === "undo") { const u = p.undo(op.source, op.target); results.push(u ? [u.status, u.confirmations, u.undone] : null); }
  else if (op.do === "add") { p.add(op.target, op.source, { now: op.now }); results.push("ok"); }
  else if (op.do === "remove") results.push(p.remove(op.target, op.source));
  else if (op.do === "seen") { p.seen(op.text); results.push("ok"); }
  else if (op.do === "phrases") results.push(p.phrases({ context: op.context, now: op.now }));
  else if (op.do === "format") { p.observeFormat(op.recordingId, op.key, op.value); results.push("ok"); }
}
console.log(JSON.stringify({ results, exported: p.export(), review: p.reviewTerms().map(t => [t.source, t.target]) }));
"""
        proc = subprocess.run(
            [node, "--input-type=module", "-e", js],
            input=json.dumps(ops),
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        ts_out = json.loads(proc.stdout)
        self.assertEqual(ts_out["results"], py_results)
        self.assertEqual(ts_out["exported"], py_export)
        self.assertEqual(ts_out["review"], py_review)


if __name__ == "__main__":
    unittest.main()
