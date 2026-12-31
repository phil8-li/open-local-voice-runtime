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
import random
import re
import subprocess
from time import perf_counter

from bench_wer_cer import corpus_mixed_error_rate, normalize_mixed_tokens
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


def _align_ref_matches(ref_tokens: list[str], hyp_tokens: list[str]) -> tuple[list[bool], int, int, int]:
    """Return (per_ref_matched, subs, dels, ins) via optimal Levenshtein DP backtrace."""
    m, n = len(ref_tokens), len(hyp_tokens)
    if m == 0:
        return [], 0, 0, n
    if n == 0:
        return [False] * m, 0, m, 0

    prefix = 0
    while prefix < m and prefix < n and ref_tokens[prefix] == hyp_tokens[prefix]:
        prefix += 1
    suffix = 0
    while suffix < (m - prefix) and suffix < (n - prefix) and ref_tokens[m - 1 - suffix] == hyp_tokens[n - 1 - suffix]:
        suffix += 1

    r = ref_tokens[prefix : m - suffix]
    h = hyp_tokens[prefix : n - suffix]
    rm, hn = len(r), len(h)
    base = rm + hn + 2
    dp = [[0] * (hn + 1) for _ in range(rm + 1)]
    op = [[0] * (hn + 1) for _ in range(rm + 1)]
    for i in range(1, rm + 1):
        dp[i][0] = i * base
        op[i][0] = 2
    for j in range(1, hn + 1):
        dp[0][j] = j * base
        op[0][j] = 3
    for i in range(1, rm + 1):
        ri = r[i - 1]
        dp_i, dp_prev, op_i = dp[i], dp[i - 1], op[i]
        for j in range(1, hn + 1):
            if ri == h[j - 1]:
                best, code = dp_prev[j - 1], 0
            else:
                best, code = dp_prev[j - 1] + base + 1, 1
            if dp_prev[j] + base < best:
                best, code = dp_prev[j] + base, 2
            if dp_i[j - 1] + base < best:
                best, code = dp_i[j - 1] + base, 3
            dp_i[j], op_i[j] = best, code

    matched = [True] * m
    for idx in range(prefix, m - suffix):
        matched[idx] = False
    subs = dels = ins = 0
    i, j = rm, hn
    while i > 0 or j > 0:
        code = op[i][j]
        if code == 0:
            matched[prefix + i - 1] = True
            i -= 1
            j -= 1
        elif code == 1:
            subs += 1
            i -= 1
            j -= 1
        elif code == 2:
            dels += 1
            i -= 1
        else:
            ins += 1
            j -= 1
    return matched, subs, dels, ins


def _case_word_counts(reference: str, before: str, after: str) -> tuple[int, int, int, int, int, int]:
    """Return (corrected, missed, damaged, correct_reviewed, errors_before, errors_after)."""
    ref_t = normalize_mixed_tokens(reference)
    bef_t = normalize_mixed_tokens(before)
    aft_t = normalize_mixed_tokens(after)
    mb, sb, db, ib = _align_ref_matches(ref_t, bef_t)
    ma, sa, da, ia = _align_ref_matches(ref_t, aft_t)
    corrected = missed = damaged = correct_reviewed = 0
    for ok_b, ok_a in zip(mb, ma):
        if ok_b:
            correct_reviewed += 1
            if not ok_a:
                damaged += 1
        else:
            if ok_a:
                corrected += 1
            else:
                missed += 1
    if ia > ib:
        damaged += ia - ib
    return corrected, missed, damaged, correct_reviewed, sb + db + ib, sa + da + ia


def compute_word_level_metrics(
    triples: Iterable[tuple[str, str, str]],
    *,
    bootstrap_samples: int = 1000,
    seed: int = 20260401,
) -> dict[str, object]:
    """Compute C8 word-level review metrics and 95% bootstrap CIs over cases/utterances."""
    per_case = [_case_word_counts(ref, bef, aft) for ref, bef, aft in triples]
    corrected = sum(c[0] for c in per_case)
    missed = sum(c[1] for c in per_case)
    damaged = sum(c[2] for c in per_case)
    correct_reviewed = sum(c[3] for c in per_case)
    errors_before = sum(c[4] for c in per_case)
    errors_after = sum(c[5] for c in per_case)

    errors_removed_rate = round((errors_before - errors_after) / errors_before, 6) if errors_before > 0 else None
    damage_rate = round(damaged / correct_reviewed, 6) if correct_reviewed > 0 else None
    damage_rate_per_2000 = round((damaged / correct_reviewed) * 2000.0, 6) if correct_reviewed > 0 else None

    err_rem_ci: dict[str, float] | None = None
    dmg_2000_ci: dict[str, float] | None = None
    n = len(per_case)
    if n > 0 and bootstrap_samples > 0:
        rng = random.Random(seed)
        boot_err_rem: list[float] = []
        boot_dmg_2000: list[float] = []
        for _ in range(bootstrap_samples):
            eb = ea = dmg = cr = 0
            for _ in range(n):
                _, _, d_i, cr_i, eb_i, ea_i = per_case[rng.randrange(n)]
                dmg += d_i
                cr += cr_i
                eb += eb_i
                ea += ea_i
            if eb > 0:
                boot_err_rem.append((eb - ea) / eb)
            if cr > 0:
                boot_dmg_2000.append((dmg / cr) * 2000.0)
        if boot_err_rem:
            boot_err_rem.sort()
            lo = boot_err_rem[int(0.025 * (len(boot_err_rem) - 1))]
            hi = boot_err_rem[int(0.975 * (len(boot_err_rem) - 1))]
            err_rem_ci = {"low": round(lo, 6), "high": round(hi, 6)}
        if boot_dmg_2000:
            boot_dmg_2000.sort()
            lo = boot_dmg_2000[int(0.025 * (len(boot_dmg_2000) - 1))]
            hi = boot_dmg_2000[int(0.975 * (len(boot_dmg_2000) - 1))]
            dmg_2000_ci = {"low": round(lo, 6), "high": round(hi, 6)}

    return {
        "cases": n,
        "corrected_words": corrected,
        "missed_words": missed,
        "damaged_words": damaged,
        "correct_words_reviewed": correct_reviewed,
        "errors_before": errors_before,
        "errors_after": errors_after,
        "errors_removed_rate": errors_removed_rate,
        "damage_rate": damage_rate,
        "damage_rate_per_2000": damage_rate_per_2000,
        "ci95": {
            "bootstrap_samples": bootstrap_samples,
            "errors_removed_rate": err_rem_ci,
            "damage_rate_per_2000": dmg_2000_ci,
        },
    }


def evaluate(cases: Iterable[Mapping[str, object]], propose: Proposer, golden: Callable[[Mapping[str, object]], tuple[str, set[_Edit]]],
             terms: Callable[[Mapping[str, object]], Iterable[object]] = lambda case: ()) -> dict[str, object]:
    """Edits against the golden edits. An applied edit that is not golden is broken, wherever it is."""
    applied = right = wanted = numbers = negations = must_fix = fixed = untouched = touched = 0
    pairs_before, pairs_after, failures, times = [], [], [], []
    word_triples: list[tuple[str, str, str]] = []
    count = 0
    for case in cases:
        count += 1
        text = str(case["text"])
        expected_text, expected = golden(case)
        started = perf_counter()
        outcome = validate_review(text, propose(case), terms=terms(case))  # type: ignore[arg-type]
        times.append((perf_counter() - started) * 1000)
        word_triples.append((expected_text, text, outcome.text))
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
        "word_level": compute_word_level_metrics(word_triples),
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
        joined_before = join_transcript(raw)
        joined_after = join_transcript([outcome.text for outcome in outcomes])
        rates = [corpus_mixed_error_rate([(group["full_reference"], joined)])
                 for joined in (joined_before, joined_after)]
        # If per-utterance references are present, bootstrap over utterances; else over group.
        utter_refs = [commit.get("reference") for commit in group["speech_commits"]]
        if all(isinstance(r, str) for r in utter_refs) and utter_refs:
            triples = [(str(r), b, o.text) for r, b, o in zip(utter_refs, raw, outcomes)]
        else:
            triples = [(group["full_reference"], joined_before, joined_after)]
        results.append({"language": group["language"], "utterances": len(raw), "applied_edits": sum(len(outcome.edits) for outcome in outcomes),
                        "error_rate_before": round(rates[0].rate, 4), "error_rate_after": round(rates[1].rate, 4),
                        "word_level": compute_word_level_metrics(triples)})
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
