"""Tests for Goal 6 evidence-based correction (local_voice_runtime/evidence.py) and bench_evidence.py.

Standard library only. Covers multi-signal evidence gating, real-word homophone traps,
tie-breaking, protected number/date/negation invariants, personal 'evidence'-mode terms,
reviewer composition, privacy/zero-import guarantees, and ablation harness smoke tests.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import unittest

from local_voice_runtime.evidence import (
    ALL_SIGNALS,
    compose_reviewers,
    evidence_reviewer,
)
from local_voice_runtime.profile import ProfileTerm, TermProfile
from local_voice_runtime.review import (
    ReviewController,
    ReviewRequest,
    ReviewTerm,
    glossary_reviewer,
    validate_review,
)


def _active_term(source: str | None, target: str, *, mode: str = "evidence") -> ProfileTerm:
    return ProfileTerm(
        source=source,
        target=target,
        status="active",
        mode=mode,  # type: ignore[arg-type]
        confirmations=2,
        undone=0,
        last_used=100,
        context=(),
        manual=False,
    )


class EvidenceReviewerTests(unittest.TestCase):
    def test_real_word_homophone_fixed_only_with_two_corroborating_signals(self) -> None:
        reviewer = evidence_reviewer(min_signals=2)

        # 2 signals (alternatives + context): "open the fail" -> "open the file"
        req_two = ReviewRequest(
            text="Please open the fail right now.",
            alternatives=("Please open the file right now.",),
            context="The config file is stored in the folder.",
        )
        edits = list(reviewer(req_two))
        outcome = validate_review(req_two.text, edits)
        self.assertEqual(outcome.text, "Please open the file right now.")
        self.assertEqual(len(outcome.edits), 1)

        # Only 1 signal (alternatives alone, no context/terms) -> NO edit!
        req_alt_only = ReviewRequest(
            text="Please open the fail right now.",
            alternatives=("Please open the file right now.",),
            context="",
        )
        self.assertEqual(list(reviewer(req_alt_only)), [])

        # Only 1 signal (context alone, no alternatives/terms) -> NO edit!
        req_ctx_only = ReviewRequest(
            text="Please open the fail right now.",
            alternatives=(),
            context="The config file is stored in the folder.",
        )
        self.assertEqual(list(reviewer(req_ctx_only)), [])

    def test_trap_sentence_protected_when_source_word_is_in_context_or_single_signal(self) -> None:
        reviewer = evidence_reviewer(min_signals=2)

        # Trap: "the build will fail" when BOTH "fail" AND "file" appear in context.
        # Context must NOT vote for replacing "fail" because "fail" itself is in context!
        req_both_in_ctx = ReviewRequest(
            text="The build will fail if the config is wrong.",
            alternatives=("The build will file if the config is wrong.",),
            context="Check why the build can fail when the file is missing.",
        )
        self.assertEqual(list(reviewer(req_both_in_ctx)), [])

        # Trap: single signal only (no alternative, only context "file").
        req_no_alt = ReviewRequest(
            text="The build will fail if the config is wrong.",
            alternatives=(),
            context="Upload the file to the server.",
        )
        self.assertEqual(list(reviewer(req_no_alt)), [])

    def test_context_veto_blocks_alternatives_plus_terms_when_source_in_context(self) -> None:
        terms = (_active_term("fail", "file"),)
        reviewer = evidence_reviewer(terms=lambda: terms, min_signals=2)
        req = ReviewRequest(
            text="The build will fail if the config is missing.",
            alternatives=("The build will file if the config is missing.",),
            context="Check why builds fail when the file is missing.",
        )
        self.assertEqual(list(reviewer(req)), [])

    def test_tie_between_two_candidates_proposes_nothing(self) -> None:
        # Both "file" and "foil" have 2 signals (alternatives + terms) -> tie -> NO edit!
        terms = (_active_term("fail", "file"), _active_term("fail", "foil"))
        reviewer = evidence_reviewer(terms=lambda: terms, min_signals=2)
        req = ReviewRequest(
            text="Check the fail in the box.",
            alternatives=("Check the file in the box.", "Check the foil in the box."),
            context="",
        )
        self.assertEqual(list(reviewer(req)), [])

    def test_protected_numbers_dates_amounts_and_negations_are_never_changed(self) -> None:
        terms = (_active_term("won", "one"), _active_term("not", "knot"))
        reviewer = evidence_reviewer(terms=lambda: terms, min_signals=1)

        cases = [
            ReviewRequest(
                text="We paid 50 dollars on Monday and did not leave.",
                alternatives=("We paid 15 dollars on Tuesday and did knot leave.",),
                context="Tuesday 15 dollars knot",
            ),
            ReviewRequest(
                text="He won the race without delay.",
                alternatives=("He one the race with delay.",),
                context="one with",
            ),
            ReviewRequest(
                text="今天没有二十个人来。",
                alternatives=("今天也有三十个人来。",),
                context="三十 也",
            ),
        ]
        for req in cases:
            with self.subTest(text=req.text):
                edits = list(reviewer(req))
                outcome = validate_review(req.text, edits)
                self.assertEqual(outcome.text, req.text)

    def test_evidence_mode_personal_term_fixed_with_corroboration_and_not_alone(self) -> None:
        profile = TermProfile("p1")
        # Single real word "fail" -> "file" is always mode="evidence" in TermProfile.
        profile.learn("r1", "open the fail", "open the file", now=1)
        profile.learn("r2", "open the fail", "open the file", now=2)
        ev_terms = profile.evidence_terms()
        self.assertEqual(len(ev_terms), 1)
        self.assertEqual(ev_terms[0].mode, "evidence")
        self.assertEqual(profile.review_terms(), ())

        reviewer = evidence_reviewer(terms=profile.evidence_terms, min_signals=2)
        # With terms alone (1 signal) -> untouched!
        self.assertEqual(list(reviewer(ReviewRequest("The test might fail today."))), [])

        # With terms + context (2 signals) -> fixed!
        req = ReviewRequest(
            text="Please send the fail today.",
            context="Attach the file before noon.",
        )
        outcome = validate_review(req.text, reviewer(req))
        self.assertEqual(outcome.text, "Please send the file today.")

    def test_compose_reviewers_combines_always_glossary_and_evidence_without_overlap(self) -> None:
        always_terms = (ReviewTerm("beta star", "BetaStore", "homophone"),)
        ev_terms = (_active_term("fail", "file", mode="evidence"),)
        combined = compose_reviewers(
            glossary_reviewer(always_terms),
            evidence_reviewer(terms=lambda: ev_terms, min_signals=2),
        )
        req = ReviewRequest(
            text="Check beta star and open the fail now.",
            alternatives=("Check beta star and open the file now.",),
            context="file storage",
        )
        outcome = validate_review(req.text, combined(req), terms=always_terms)
        self.assertEqual(outcome.text, "Check BetaStore and open the file now.")
        self.assertEqual(len(outcome.edits), 2)

    def test_chinese_and_mixed_evidence_fix_and_sentence_start_casing(self) -> None:
        terms = (
            _active_term("记要", "纪要", mode="evidence"),
            _active_term("fail", "file", mode="evidence"),
        )
        reviewer = evidence_reviewer(terms=lambda: terms, min_signals=2)

        req_zh = ReviewRequest(
            text="请发送会议记要给大家。",
            alternatives=("请发送会议纪要给大家。",),
            context="今天整理会议纪要",
        )
        out_zh = validate_review(req_zh.text, reviewer(req_zh))
        self.assertEqual(out_zh.text, "请发送会议纪要给大家。")

        # Sentence-start capital preserved when target is lowercase.
        req_cap = ReviewRequest(
            text="Fail is ready to download.",
            alternatives=("File is ready to download.",),
            context="Download the file now.",
        )
        out_cap = validate_review(req_cap.text, reviewer(req_cap))
        self.assertEqual(out_cap.text, "File is ready to download.")

    def test_leading_vowel_onset_matches_profile_sound_gate(self) -> None:
        """Onset pre-filter must match profile._onsets_agree (e.g. 'engine x' -> 'nginx')."""
        terms = (_active_term(None, "nginx", mode="evidence"),)
        reviewer = evidence_reviewer(terms=lambda: terms, min_signals=2)
        req = ReviewRequest(
            text="Check engine x now.",
            context="Deploy nginx now.",
        )
        outcome = validate_review(req.text, reviewer(req))
        self.assertEqual(outcome.text, "Check nginx now.")

    def test_evidence_reviewer_agrees_with_review_controller_on_word_after_number(self) -> None:
        """No terms= bypass: word after a number must not trigger review-rejected in ReviewController."""
        terms = (_active_term("fail", "file", mode="evidence"),)
        reviewer = evidence_reviewer(terms=lambda: terms, min_signals=2)
        req = ReviewRequest(
            text="Check 3 fail today.",
            alternatives=("Check 3 file today.",),
            context="Open the file today.",
        )
        self.assertEqual(list(reviewer(req)), [])
        with ReviewController(reviewer, timeout_ms=1500) as ctrl:
            ctrl.commit(
                "u-num",
                req.text,
                alternatives=req.alternatives,
                context=req.context,
            )
            self.assertTrue(ctrl.wait(2.0))
            snap = ctrl.snapshot("u-num")
            self.assertEqual(snap.state, "unchanged")
            self.assertIsNone(snap.error)
            self.assertEqual(snap.display_text, req.text)

    def test_compose_reviewers_validates_before_reserving_and_handles_zero_width_and_mappings(self) -> None:
        from types import MappingProxyType

        # (a) Invalid edit from reviewer 1 must NOT shadow valid edit from reviewer 2.
        def bad_rev1(_req: ReviewRequest):
            return [MappingProxyType({"start": 0, "end": 18, "before": "Open the fail now.", "after": "999", "kind": "term"})]

        def good_rev2(_req: ReviewRequest):
            return [MappingProxyType({"start": 9, "end": 13, "before": "fail", "after": "file", "kind": "homophone"})]

        composed = compose_reviewers(bad_rev1, good_rev2)
        out = validate_review("Open the fail now.", composed(ReviewRequest("Open the fail now.")))
        self.assertEqual(out.text, "Open the file now.")

        # (b) Duplicate zero-width insertions must deduplicate cleanly (not cause overlap rejection).
        def comma_rev(_req: ReviewRequest):
            return [{"start": 5, "end": 5, "before": "", "after": ",", "kind": "punctuation"}]

        composed_zw = compose_reviewers(comma_rev, comma_rev)
        out_zw = validate_review("Hello world today.", composed_zw(ReviewRequest("Hello world today.")))
        self.assertEqual(out_zw.text, "Hello, world today.")

        # (c) Bool start/end must be rejected, not coerced via int().
        def bool_rev(_req: ReviewRequest):
            return [{"start": False, "end": True, "before": "H", "after": "h", "kind": "casing"}]

        self.assertEqual(compose_reviewers(bool_rev)(ReviewRequest("Hello")), [])

    def test_controller_integration_with_alternatives_and_context(self) -> None:
        reviewer = evidence_reviewer(min_signals=2)
        with ReviewController(reviewer, timeout_ms=1500) as ctrl:
            ctrl.commit(
                "u1",
                "Please open the fail.",
                alternatives=("Please open the file.",),
                context="Config file location",
            )
            self.assertTrue(ctrl.wait(2.0))
            snap = ctrl.snapshot("u1")
            self.assertEqual(snap.state, "reviewed")
            self.assertEqual(snap.display_text, "Please open the file.")
            undone = ctrl.undo("u1")
            self.assertEqual(undone.display_text, "Please open the fail.")

    def test_signal_validation_and_privacy_and_zero_engine_imports(self) -> None:
        canary = "zanzibarSecretTerm"
        reviewer = evidence_reviewer(
            terms=lambda: (_active_term(canary, "ZanzibarTarget"),),
            context=lambda: f"context {canary}",
            signals=ALL_SIGNALS,
            min_signals=2,
        )
        rep = repr(reviewer)
        self.assertNotIn(canary, rep)
        self.assertNotIn("ZanzibarTarget", rep)

        composed = compose_reviewers(reviewer)
        self.assertNotIn(canary, repr(composed))

        with self.assertRaises(ValueError):
            evidence_reviewer(signals=("bogus",))  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            evidence_reviewer(min_signals=0)

        code = (
            "import sys\n"
            "import local_voice_runtime.evidence\n"
            "for mod in ('numpy', 'faster_whisper', 'sherpa_onnx', 'socket', 'ssl', 'http.client', 'urllib.request'):\n"
            "    assert mod not in sys.modules, mod\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(Path(__file__).resolve().parent),
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)


class BenchEvidenceSmokeTests(unittest.TestCase):
    def test_bench_evidence_json_runs_and_reports_ablation_without_leaks(self) -> None:
        import bench_evidence

        report = bench_evidence.run(bootstrap_samples=100)
        self.assertIn("ceiling", report)
        self.assertIn("groups", report)
        self.assertIn("real_word_errors", report["groups"])
        self.assertIn("clean_control", report["groups"])
        self.assertIn("honest_limitations", report)
        self.assertEqual(report["groups"]["clean_control"]["cases"], 60)
        self.assertFalse(report["groups"]["clean_control"]["independent_real_words_gate_applicable"])

        ablation = report["groups"]["real_word_errors"]["ablation"]
        for cfg in (
            "none",
            "all_min2",
            "all_min1",
            "no_alternatives",
            "no_terms",
            "no_context",
            "alternatives_only",
            "terms_only",
            "context_only",
        ):
            self.assertIn(cfg, ablation)
            self.assertIn("damage_rate_per_2000_upper_95", ablation[cfg])
            self.assertIn("errors_removed_rate", ablation[cfg])

        # Clean control at min_signals=2 has 0 damaged words on all 60 distinct sentences.
        clean_min2 = report["groups"]["clean_control"]["ablation"]["all_min2"]
        self.assertEqual(clean_min2["damaged_words"], 0)

        # Zero transcript sentences in JSON output.
        dumped = json.dumps(report, ensure_ascii=False)
        self.assertNotIn("The build will fail", dumped)
        self.assertNotIn("open the fail", dumped)


class FasterWhisperAlternativesUnitTests(unittest.TestCase):
    def test_faster_whisper_alternatives_opt_in_and_default_unchanged(self) -> None:
        import struct
        from types import ModuleType
        from unittest import mock
        from local_voice_runtime import engines as eng_mod
        from local_voice_runtime.contracts import EngineInfo, RecognitionRequest

        class _FakeArr(list):
            @property
            def shape(self):
                return (80, len(self))

            def astype(self, _d):
                return self

            def __truediv__(self, other):
                return _FakeArr([x / other for x in self])

            def __getitem__(self, key):
                if isinstance(key, tuple):
                    return _FakeArr(list(self)[key[1]])
                return super().__getitem__(key)

        class _FakeNp:
            float32 = "float32"

            @staticmethod
            def frombuffer(buf, dtype="<i2"):
                return _FakeArr(list(struct.unpack(f"<{len(buf)//2}h", buf)))

            @staticmethod
            def pad(arr, _pad_width):
                return arr

        class _FakeInner:
            is_multilingual = True

            def __init__(self):
                self.generate_calls = 0

            def generate(self, enc, prompts, **kwargs):
                self.generate_calls += 1
                self.last_kwargs = kwargs
                res = type("_Gen", (), {"sequences_ids": [[10], [40], [50], [20], [30], [20]]})()
                return [res]

        class _FakeModel:
            max_length = 448
            hf_tokenizer = object()

            def __init__(self):
                self.model = _FakeInner()
                self.feature_extractor = type("_FE", (), {"nb_max_frames": 3000, "__call__": lambda _s, a: _FakeArr([0.0] * 10)})()

            def encode(self, features):
                return features

            def get_prompt(self, tok, prev, **kwargs):
                return [1, 2, 3]

            def transcribe(self, samples, **kwargs):
                seg = type("_Seg", (), {"text": "open the fail", "tokens": [50363, 10, 50400], "words": []})()
                info = type("_Info", (), {"language": "en"})()
                return [seg], info

        class _FakeTok:
            timestamp_begin = 50363

            def __init__(self, *_a, **_kw):
                pass

            def decode(self, ids):
                mapping = {
                    10: "open the fail",
                    20: "open the file",
                    30: "open the foil",
                    40: "x" * 33_000,  # exceeds VOICE_STREAM_MAX_TEXT_BYTES (32768)
                    50: "bad \ud800 surrogate",  # lone surrogate must be skipped per candidate
                }
                return mapping.get(ids[0], "") if ids else ""

        fake_tok_mod = ModuleType("faster_whisper.tokenizer")
        fake_tok_mod.Tokenizer = _FakeTok  # type: ignore[attr-defined]
        fake_fw_mod = ModuleType("faster_whisper")
        fake_fw_mod.tokenizer = fake_tok_mod  # type: ignore[attr-defined]

        inst = object.__new__(eng_mod._FasterWhisperEngine)
        inst._np = _FakeNp()
        inst._language = "en"
        inst._model = _FakeModel()
        inst._timestamp_begin = 50363
        inst.info = EngineInfo("faster-whisper:stub", word_times=True, phrases=True, alternatives=True)

        pcm = b"\x00\x00" * 1600
        with mock.patch.dict(sys.modules, {"faster_whisper": fake_fw_mod, "faster_whisper.tokenizer": fake_tok_mod}):
            # Default alternatives=0 does NOT invoke beam generate().
            r0 = inst.run(RecognitionRequest(pcm=pcm, start_sample=0, final=True, alternatives=0))
            self.assertEqual(r0.text, "open the fail")
            self.assertEqual(r0.alternatives, ())
            self.assertEqual(inst._model.model.generate_calls, 0)

            # Opt-in alternatives=2 on final returns deduplicated non-primary alternatives best-first.
            r2 = inst.run(RecognitionRequest(pcm=pcm, start_sample=0, final=True, alternatives=2))
            self.assertEqual(r2.text, "open the fail")
            self.assertEqual(r2.alternatives, ("open the file", "open the foil"))
            self.assertEqual(inst._model.model.generate_calls, 1)

            # Non-final partial never invokes beam generate() even if alternatives > 0.
            rp = inst.run(RecognitionRequest(pcm=pcm, start_sample=0, final=False, alternatives=2))
            self.assertEqual(rp.alternatives, ())
            self.assertEqual(inst._model.model.generate_calls, 1)

            # Cancelled mid-alternatives stops before generate().
            calls = 0

            def cancel_before_gen() -> bool:
                nonlocal calls
                calls += 1
                return calls >= 6  # allow transcribe() + feature_extractor + encode, cancel before generate

            rc = inst.run(
                RecognitionRequest(
                    pcm=pcm, start_sample=0, final=True, alternatives=2, cancelled=cancel_before_gen
                )
            )
            self.assertEqual(rc.alternatives, ())
            self.assertEqual(inst._model.model.generate_calls, 1)


if __name__ == "__main__":
    unittest.main()
