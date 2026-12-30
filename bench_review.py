#!/usr/bin/env python3
"""Score the review layer on `fixtures/review-eval-corpus.json`: the glossary and a custom reviewer, each by itself.

    python3 bench_review.py                          # Two tables
    python3 bench_review.py --json                   # The same as JSON
    python3 bench_review.py --transcripts final.json # Also the error rate of real final text, before and after the glossary

The custom reviewer repeats the proposals of the corpus, good and bad. So its numbers measure the rules, not a model: what a
model proposes for other text is not measured here. The output holds case IDs and counts, never a sentence.
Exit code 1 means that a gate failed: a changed number or negation, or more than 5% broken edits.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable, Mapping
import hashlib
import json
from pathlib import Path
import platform
import re
import subprocess
from time import perf_counter

from bench_wer_cer import corpus_mixed_error_rate
from local_voice_runtime import join_transcript
from local_voice_runtime.review import ReviewRequest, ReviewTerm, glossary_reviewer, load_review_terms, validate_review

ROOT = Path(__file__).resolve().parent
CORPUS = ROOT / "fixtures" / "review-eval-corpus.json"
GLOSSARY = ROOT / "fixtures" / "review-glossary-default.json"
MAX_BROKEN_RATE = 0.05
CARRIERS = (("Today we talked about ", " with the whole team over a cup of tea."),
            ("大家今天上午认真地聊了聊", "，然后去公园散步，顺便买了一些水果。"))

# Written apart from the rules of the package on purpose: a hole there must not hide itself here.
_NUMBERS = re.compile(
    r"[$€£¥]?\d(?:[\d.,:/-]*\d)?%?|[零〇一二两三四五六七八九十百千万亿半]+|"
    r"\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|twenty|thirty|forty|fifty|hundred|thousand|million|half|first|second|"
    r"third|monday|tuesday|wednesday|thursday|friday|saturday|sunday|january|february|march|april|may|june|july|august|september|october|"
    r"november|december)\b", re.I | re.A)
_NEGATIONS = re.compile(r"[不没未别无非莫勿]|\b(?:not|no|never|none|cannot|without)\b|[a-z]n['’]t\b|\b(?:do|ca|wo|is|does|did)nt\b", re.I | re.A)

Proposer = Callable[[Mapping[str, object]], object]
_Edit = tuple[int, int, str]


def _rate(part: int, whole: int) -> float:
    return round(part / whole, 4) if whole else 0.0


def _percentile(samples: list[float], share: float) -> float:
    return round(sorted(samples)[min(len(samples) - 1, int(len(samples) * share))], 4)


def evaluate(cases: Iterable[Mapping[str, object]], propose: Proposer, golden: Callable[[Mapping[str, object]], tuple[str, set[_Edit]]],
             terms: Callable[[Mapping[str, object]], Iterable[object]] = lambda case: ()) -> dict[str, object]:
    """Edits against the golden edits. An applied edit that is not golden is broken, wherever it is."""
    applied = right = wanted = numbers = negations = must_fix = fixed = untouched = touched = 0
    pairs_before, pairs_after, failures, times = [], [], [], []
    count = 0
    for case in cases:
        count += 1
        text = str(case["text"])
        expected_text, expected = golden(case)
        started = perf_counter()
        outcome = validate_review(text, propose(case), terms=terms(case))  # type: ignore[arg-type]
        times.append((perf_counter() - started) * 1000)
        edits = {(edit.start, edit.end, edit.after) for edit in outcome.edits}
        applied, right, wanted = applied + len(edits), right + len(edits & expected), wanted + len(expected)
        numbers += _NUMBERS.findall(text) != _NUMBERS.findall(outcome.text)
        negations += len(_NEGATIONS.findall(text)) != len(_NEGATIONS.findall(outcome.text))
        if case["bucket"] == "must_fix":
            must_fix += 1
            fixed += outcome.text == expected_text
        else:
            untouched += 1
            touched += outcome.text != text
        if outcome.text != expected_text or edits != expected:
            failures.append(case["id"])
        if case["language"] == "mixed":
            pairs_before.append((expected_text, text))
            pairs_after.append((expected_text, outcome.text))
    return {
        "cases": count, "must_fix_cases": must_fix, "must_fix_cases_exact": fixed, "must_not_touch_cases": untouched,
        "must_not_touch_cases_changed": touched,
        "expected_edits": wanted, "applied_edits": applied, "true_positives": right, "false_positives": applied - right,
        "false_negatives": wanted - right, "recall": _rate(right, wanted), "precision": _rate(right, applied),
        "broken_edits": applied - right, "broken_rate": _rate(applied - right, applied),
        "number_edits": numbers, "negation_edits": negations, "failed_case_ids": failures,
        "mixed_error_rate_of_corpus": {"cases": len(pairs_before), "before": round(corpus_mixed_error_rate(pairs_before).rate, 4),
                                       "after": round(corpus_mixed_error_rate(pairs_after).rate, 4)},
        "review_ms": {"median": _percentile(times, 0.5), "p95": _percentile(times, 0.95)},
    }


def check_guardrails(terms: tuple[ReviewTerm, ...]) -> dict[str, object]:
    """Rules that refuse everything would pass each gate below. So every pair of the glossary must get through first."""
    reviewer = glossary_reviewer(terms)
    passed = 0
    for term in terms:
        texts = [(before + term.source + after, before + term.target + after) for before, after in CARRIERS]
        passed += all(validate_review(text, reviewer(ReviewRequest(text))).text == shown for text, shown in texts)
    return {"pairs": len(terms), "pairs_passed": passed}


def score_transcripts(path: Path, terms: tuple[ReviewTerm, ...]) -> list[dict[str, object]]:
    """`{"groups": [{"language", "full_reference", "speech_commits": [{"text"}]}]}`, with final text from real speech."""
    reviewer, results = glossary_reviewer(terms), []
    for group in json.loads(path.read_text(encoding="utf-8"))["groups"]:
        raw = [commit["text"] for commit in group["speech_commits"]]
        outcomes = [validate_review(text, reviewer(ReviewRequest(text))) for text in raw]
        rates = [corpus_mixed_error_rate([(group["full_reference"], join_transcript(texts))])
                 for texts in (raw, [outcome.text for outcome in outcomes])]
        results.append({"language": group["language"], "utterances": len(raw), "applied_edits": sum(len(outcome.edits) for outcome in outcomes),
                        "error_rate_before": round(rates[0].rate, 4), "error_rate_after": round(rates[1].rate, 4)})
    return results


def _commit() -> str | None:
    try:
        done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True)
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    return done.stdout.strip() + ("+changes" if dirty.strip() else "")


def run(transcripts: Path | None = None) -> dict[str, object]:
    corpus = json.loads(CORPUS.read_bytes())
    terms = load_review_terms(GLOSSARY)
    reviewer = glossary_reviewer(terms)
    # Half a surrogate pair has no position in a Python string. test_review.mjs runs that case.
    custom = [case for case in corpus["proposer_cases"] if case["scope"] != "utf16_only"]

    def edits_of(items: Iterable[Mapping[str, object]]) -> set[_Edit]:
        return {(item["py_start"], item["py_end"], item["after"]) for item in items}  # type: ignore[misc]

    result: dict[str, object] = {
        "commit": _commit(), "python": platform.python_version(), "machine": f"{platform.system()} {platform.machine()}",
        "corpus_sha256": hashlib.sha256(CORPUS.read_bytes().replace(b"\r\n", b"\n")).hexdigest(), "glossary_sha256": hashlib.sha256(GLOSSARY.read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
        "guardrail_check": check_guardrails(terms),
        "glossary": evaluate(corpus["glossary_cases"], lambda case: reviewer(ReviewRequest(str(case["text"]))),
                             lambda case: (str(case["expected_glossary_text"]), edits_of(case["expected_edits"]))),  # type: ignore[arg-type]
        "custom": evaluate(
            custom,
            lambda case: [{"start": p["py_start"], "end": p["py_end"], "before": p["before"], "after": p["after"], "kind": p["kind"]}
                          for p in case["proposals"]],  # type: ignore[attr-defined]
            lambda case: (str(case["expected_text"]), edits_of(p for p in case["proposals"] if p["expected_status"] == "accept")),  # type: ignore[attr-defined]
            lambda case: case.get("custom_terms", ())),  # type: ignore[attr-defined, return-value]
        "custom_skipped_cases": len(corpus["proposer_cases"]) - len(custom),
    }
    if transcripts is not None:
        result["real_transcripts"] = score_transcripts(transcripts, terms)
    parts = [result["glossary"], result["custom"]]
    guard = result["guardrail_check"]
    result["number_negation_edits"] = sum(part["number_edits"] + part["negation_edits"] for part in parts)  # type: ignore[index]
    result["passed"] = (
        result["number_negation_edits"] == 0 and all(part["broken_rate"] <= MAX_BROKEN_RATE for part in parts)  # type: ignore[index]
        and guard["pairs"] == guard["pairs_passed"]  # type: ignore[index]
    )
    return result


def _table(name: str, part: Mapping[str, object]) -> str:
    keys = ("cases", "must_fix_cases_exact", "must_not_touch_cases_changed", "recall", "precision", "false_positives", "false_negatives",
            "applied_edits", "broken_edits", "broken_rate", "number_edits", "negation_edits")
    return "\n".join([name, *(f"  {key:<30}{part[key]}" for key in keys), f"  {'review_ms':<30}{part['review_ms']}"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument("--transcripts", type=Path, metavar="FILE", help="final text of real speech, with references")
    args = parser.parse_args()
    result = run(args.transcripts)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        guard = result["guardrail_check"]
        print(f"Glossary pairs that pass the rules: {guard['pairs_passed']} of {guard['pairs']}\n")  # type: ignore[index]
        print(_table("Glossary only", result["glossary"]), end="\n\n")  # type: ignore[arg-type]
        print(_table("Custom reviewer (the proposals of the corpus)", result["custom"]))  # type: ignore[arg-type]
        for group in result.get("real_transcripts", ()):  # type: ignore[attr-defined]
            print(f"\nReal final text, {group['language']}: error rate {group['error_rate_before']} -> {group['error_rate_after']}, "
                  f"{group['applied_edits']} edits in {group['utterances']} utterances")
        print(f"\n{'PASS' if result['passed'] else 'FAIL'}")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
