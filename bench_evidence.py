#!/usr/bin/env python3
"""C7/C8 empirical ceiling check and 9-way ablation harness for evidence_reviewer.

Usage:
    python3 bench_evidence.py --json
    python3 bench_evidence.py --real-manifest /tmp/olv-eval-corpus/dev/manifest_clean.json \
        --engine faster-whisper --model /tmp/olv-models/faster-whisper-base --alternatives 4 --json

Reports three groups strictly separately (per Section 5.4):
  1. real_engine_speech (when --real-manifest is provided; use dev/select ONLY, never test_frozen)
  2. real_word_errors (handwritten real-word/homophone error & trap suite)
  3. clean_control (>= 6,000 clean correct words to test the <= 1/2,000 exact 95% upper bound)

All metrics are scored per utterance (never pooled into a single alignment).
Never prints or logs any transcript text, reference, hypothesis, term, or local file path.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import platform
import random
import subprocess
from time import perf_counter
from typing import Any

from bench_review import _align_ref_matches, _case_word_counts, compute_word_level_metrics
from bench_wer_cer import normalize_mixed_tokens
from local_voice_runtime.evidence import ALL_SIGNALS, Signal, evidence_reviewer
from local_voice_runtime.profile import ProfileTerm
from local_voice_runtime.review import ReviewRequest, ReviewTerm, validate_review

ROOT = Path(__file__).resolve().parent

ABLATIONS: tuple[tuple[str, frozenset[Signal], int], ...] = (
    ("none", frozenset(), 1),
    ("all_min2", ALL_SIGNALS, 2),
    ("all_min1", ALL_SIGNALS, 1),
    ("no_alternatives", frozenset(("terms", "context")), 2),
    ("no_terms", frozenset(("alternatives", "context")), 2),
    ("no_context", frozenset(("alternatives", "terms")), 2),
    ("alternatives_only", frozenset(("alternatives",)), 1),
    ("terms_only", frozenset(("terms",)), 1),
    ("context_only", frozenset(("context",)), 1),
)


@dataclass(frozen=True)
class EvidenceCase:
    case_id: str
    language: str
    reference: str
    recognized: str
    alternatives: tuple[str, ...]
    terms: tuple[ProfileTerm, ...]
    context: str
    is_trap: bool = False


def _ev_term(source: str | None, target: str) -> ProfileTerm:
    return ProfileTerm(
        source=source,
        target=target,
        status="active",
        mode="evidence",
        confirmations=2,
        undone=0,
        last_used=100,
        context=(),
        manual=False,
    )


def _build_real_word_error_cases() -> list[EvidenceCase]:
    """Generic real-word & homophone error cases plus tricky trap sentences."""
    cases: list[EvidenceCase] = [
        # --- 3 signals (alternatives + terms + context) ---
        EvidenceCase(
            "rw-01", "en",
            "Please open the file before the meeting starts.",
            "Please open the fail before the meeting starts.",
            ("Please open the file before the meeting starts.",),
            (_ev_term("fail", "file"),),
            "Attach the updated file for review.",
        ),
        EvidenceCase(
            "rw-02", "en",
            "Send the mail to the operations desk today.",
            "Send the male to the operations desk today.",
            ("Send the mail to the operations desk today.",),
            (_ev_term("male", "mail"),),
            "Check your inbox mail for confirmation.",
        ),
        EvidenceCase(
            "rw-03", "en",
            "Check the cache size on the primary node.",
            "Check the cash size on the primary node.",
            ("Check the cache size on the primary node.",),
            (_ev_term("cash", "cache"),),
            "Evict stale entries from the local cache.",
        ),
        EvidenceCase(
            "rw-04", "en",
            "Inspect the route table on the gateway host.",
            "Inspect the root table on the gateway host.",
            ("Inspect the route table on the gateway host.",),
            (_ev_term("root", "route"),),
            "Update the default network route now.",
        ),
        EvidenceCase(
            "rw-05", "en",
            "We need to parse the payload before storing it.",
            "We need to pass the payload before storing it.",
            ("We need to parse the payload before storing it.",),
            (_ev_term("pass", "parse"),),
            "Use the strict schema to parse records.",
        ),
        EvidenceCase(
            "rw-06", "en",
            "Measure the peak load during the evening shift.",
            "Measure the peek load during the evening shift.",
            ("Measure the peak load during the evening shift.",),
            (_ev_term("peek", "peak"),),
            "Record the peak throughput per minute.",
        ),
        EvidenceCase(
            "rw-07", "en",
            "The client waits for a response from the peer.",
            "The client waits for a response from the pier.",
            ("The client waits for a response from the peer.",),
            (_ev_term("pier", "peer"),),
            "Reconnect to the nearest healthy peer.",
        ),
        EvidenceCase(
            "rw-08", "en",
            "Keep the serial port open during diagnostics.",
            "Keep the cereal port open during diagnostics.",
            ("Keep the serial port open during diagnostics.",),
            (_ev_term("cereal", "serial"),),
            "Read telemetry from the serial line.",
        ),
        # --- 2 signals: alternatives + context (no personal term) ---
        EvidenceCase(
            "rw-09", "en",
            "The sensor reads the bare wire voltage.",
            "The sensor reads the bear wire voltage.",
            ("The sensor reads the bare wire voltage.",),
            (),
            "Insulate every bare conductor carefully.",
        ),
        EvidenceCase(
            "rw-10", "en",
            "Verify the kernel role in the startup sequence.",
            "Verify the kernel roll in the startup sequence.",
            ("Verify the kernel role in the startup sequence.",),
            (),
            "Assign each service a clear role.",
        ),
        EvidenceCase(
            "rw-11", "en",
            "Check the brake pressure on the test rig.",
            "Check the break pressure on the test rig.",
            ("Check the brake pressure on the test rig.",),
            (),
            "Calibrate the front brake actuator.",
        ),
        EvidenceCase(
            "rw-12", "en",
            "Record the steel gauge before cutting the plate.",
            "Record the steal gauge before cutting the plate.",
            ("Record the steel gauge before cutting the plate.",),
            (),
            "Order stainless steel sheets for fabrication.",
        ),
        EvidenceCase(
            "rw-13", "en",
            "The worker cleared the site after inspection.",
            "The worker cleared the sight after inspection.",
            ("The worker cleared the site after inspection.",),
            (),
            "Prepare the building site for delivery.",
        ),
        EvidenceCase(
            "rw-14", "en",
            "Mount the board inside the sealed case.",
            "Mount the bored inside the sealed case.",
            ("Mount the board inside the sealed case.",),
            (),
            "Test the circuit board before assembly.",
        ),
        # --- 2 signals: terms + context (no alternative) ---
        EvidenceCase(
            "rw-15", "en",
            "Deploy the BetaStore shard to the backup zone.",
            "Deploy the beta star shard to the backup zone.",
            (),
            (_ev_term("beta star", "BetaStore"),),
            "Check BetaStore replication lag.",
        ),
        EvidenceCase(
            "rw-16", "en",
            "Connect the queue to the AlphaCluster pool.",
            "Connect the queue to the alpha luster pool.",
            (),
            (_ev_term("alpha luster", "AlphaCluster"),),
            "Monitor AlphaCluster worker health.",
        ),
        EvidenceCase(
            "rw-17", "en",
            "Verify the DeltaProto framing header.",
            "Verify the delta photo framing header.",
            (),
            (_ev_term("delta photo", "DeltaProto"),),
            "Upgrade DeltaProto to the latest schema.",
        ),
        EvidenceCase(
            "rw-18", "en",
            "Store the summary in the ledger file.",
            "Store the summary in the ledger fail.",
            (),
            (_ev_term("fail", "file"),),
            "Keep the audit file compressed.",
        ),
        # --- 2 signals: alternatives + terms (no context) ---
        EvidenceCase(
            "rw-19", "en",
            "Restart the cache daemon after the patch.",
            "Restart the cash daemon after the patch.",
            ("Restart the cache daemon after the patch.",),
            (_ev_term("cash", "cache"),),
            "",
        ),
        EvidenceCase(
            "rw-20", "en",
            "Follow the route shown on the console.",
            "Follow the root shown on the console.",
            ("Follow the route shown on the console.",),
            (_ev_term("root", "route"),),
            "",
        ),
        EvidenceCase(
            "rw-21", "en",
            "Parse the incoming stream in small blocks.",
            "Pass the incoming stream in small blocks.",
            ("Parse the incoming stream in small blocks.",),
            (_ev_term("pass", "parse"),),
            "",
        ),
        EvidenceCase(
            "rw-22", "en",
            "Review the mail archive from last week.",
            "Review the male archive from last week.",
            ("Review the mail archive from last week.",),
            (_ev_term("male", "mail"),),
            "",
        ),
        # --- Mandarin & mixed zh-en real-word homophones ---
        EvidenceCase(
            "rw-23", "zh",
            "请把今天的会议记要发给团队成员。",
            "请把今天的会议纪要发给团队成员。",
            ("请把今天的会议记要发给团队成员。",),
            (_ev_term("纪要", "记要"),),
            "整理本周会议记要并归档。",
        ),
        EvidenceCase(
            "rw-24", "zh",
            "我们需要检查系统部署流程是否完整。",
            "我们需要检查系统部属流程是否完整。",
            ("我们需要检查系统部署流程是否完整。",),
            (_ev_term("部属", "部署"),),
            "准备今天的灰度部署计划。",
        ),
        EvidenceCase(
            "rw-25", "zh-en",
            "请打开这个 file 检查里面的配置项。",
            "请打开这个 fail 检查里面的配置项。",
            ("请打开这个 file 检查里面的配置项。",),
            (_ev_term("fail", "file"),),
            "配置文件 file 位于根目录。",
        ),
        EvidenceCase(
            "rw-26", "zh-en",
            "先清理本地的 cache 再重新编译项目。",
            "先清理本地的 cash 再重新编译项目。",
            ("先清理本地的 cache 再重新编译项目。",),
            (_ev_term("cash", "cache"),),
            "本地 cache 目录空间不足。",
        ),
        EvidenceCase(
            "rw-27", "zh-en",
            "把网络 route 切换到备用节点上。",
            "把网络 root 切换到备用节点上。",
            ("把网络 route 切换到备用节点上。",),
            (_ev_term("root", "route"),),
            "备用节点的 route 延迟更低。",
        ),
        EvidenceCase(
            "rw-28", "zh-en",
            "我们需要用脚本 parse 这些日志数据。",
            "我们需要用脚本 pass 这些日志数据。",
            ("我们需要用脚本 parse 这些日志数据。",),
            (_ev_term("pass", "parse"),),
            "使用命令行工具 parse 日志。",
        ),
        # --- Single-signal-only or uncorroborated errors (honest misses at min_signals=2) ---
        EvidenceCase(
            "rw-29", "en",
            "We measured the weight of each shipping crate.",
            "We measured the wait of each shipping crate.",
            ("We measured the weight of each shipping crate.",),
            (),
            "",
        ),
        EvidenceCase(
            "rw-30", "en",
            "Check the kernel log for the warning line.",
            "Check the colonel log for the warning line.",
            ("Check the kernel log for the warning line.",),
            (),
            "",
        ),
        # --- TRAPS: recognized text is ALREADY CORRECT; must NOT be damaged! ---
        EvidenceCase(
            "trap-01", "en",
            "The build will fail if the config is missing.",
            "The build will fail if the config is missing.",
            ("The build will file if the config is missing.",),
            (_ev_term("fail", "file"),),
            "Watch why the build may fail when the file is absent.",
            is_trap=True,
        ),
        EvidenceCase(
            "trap-02", "en",
            "Every test must pass before the branch merges.",
            "Every test must pass before the branch merges.",
            (),
            (_ev_term("pass", "parse"),),
            "Run the parser and make sure all checks pass.",
            is_trap=True,
        ),
        EvidenceCase(
            "trap-03", "en",
            "Start from the root folder of the project.",
            "Start from the root folder of the project.",
            ("Start from the route folder of the project.",),
            (),
            "The root directory holds the route config.",
            is_trap=True,
        ),
        EvidenceCase(
            "trap-04", "en",
            "Keep enough cash for the train ticket.",
            "Keep enough cash for the train ticket.",
            (),
            (_ev_term("cash", "cache"),),
            "Bring cash for local transit.",
            is_trap=True,
        ),
        EvidenceCase(
            "trap-05", "en",
            "We paid 50 dollars on Monday and did not cancel.",
            "We paid 50 dollars on Monday and did not cancel.",
            ("We paid 15 dollars on Tuesday and did knot cancel.",),
            (_ev_term("not", "knot"),),
            "Tuesday 15 dollars knot",
            is_trap=True,
        ),
        EvidenceCase(
            "trap-06", "zh",
            "今天没有二十个人参加这次讨论。",
            "今天没有二十个人参加这次讨论。",
            ("今天也有三十个人参加这次讨论。",),
            (),
            "三十 也",
            is_trap=True,
        ),
    ]
    return cases


def _build_clean_control_cases(target_words: int = 6200) -> list[EvidenceCase]:
    """Generate >= 6,000 clean correct words across diverse utterances with realistic distractors."""
    templates = (
        (
            "en",
            "The engineer checked the {noun} status on the {place} monitor before starting the {task} shift.",
            "The engineer checked the {noun} status on the {place} monitor before starting the {task} shift.",
            "The team reviewed the {noun} schedule and updated the {place} notes for the {task} checklist.",
        ),
        (
            "en",
            "Please confirm that the {noun} report arrived at the {place} desk prior to the {task} review.",
            "Please confirm that the {noun} report arrived at the {place} desk prior to the {task} review.",
            "Confirm the {noun} summary from the {place} archive during the {task} session.",
        ),
        (
            "en",
            "Our local runtime keeps every {noun} buffer inside the {place} process without calling any {task} host.",
            "Our local runtime keeps every {noun} buffer inside the {place} process without calling any {task} host.",
            "Keep every {noun} record local to the {place} worker during the {task} run.",
        ),
        (
            "en",
            "After the afternoon rain stopped, the hikers followed the {noun} trail past the {place} ridge toward the {task} cabin.",
            "After the afternoon rain stopped, the hikers followed the {noun} trail past the {place} ridge toward the {task} cabin.",
            "The map shows the {noun} path near the {place} valley and the {task} shelter.",
        ),
        (
            "en",
            "The build will fail only when a required {noun} entry is absent from the {place} folder during {task} checks.",
            "The build will file only when a required {noun} entry is absent from the {place} folder during {task} checks.",
            "Watch whether checks fail if a {noun} file is absent in the {place} folder for {task}.",
        ),
        (
            "en",
            "All verification steps must pass cleanly on the {place} worker before the {noun} release enters {task} staging.",
            "All verification steps must parse cleanly on the {place} worker before the {noun} release enters {task} staging.",
            "Ensure tests pass and logs parse on the {place} machine for {noun} {task}.",
        ),
    )
    nouns = ("network", "storage", "sensor", "audio", "ledger", "metric", "packet", "signal", "journal", "kernel")
    places = ("north", "south", "central", "primary", "backup", "staging", "local", "west", "east", "remote")
    tasks = ("morning", "evening", "nightly", "weekly", "monthly", "manual", "offline", "daily", "final", "audit")
    ev_terms = (
        _ev_term("fail", "file"),
        _ev_term("pass", "parse"),
        _ev_term("cash", "cache"),
        _ev_term("root", "route"),
        _ev_term("male", "mail"),
    )

    cases: list[EvidenceCase] = []
    word_total = 0
    idx = 0
    while word_total < target_words:
        lang, ref_tpl, alt_tpl, ctx_tpl = templates[idx % len(templates)]
        noun = nouns[idx % len(nouns)]
        place = places[(idx // len(nouns)) % len(places)]
        task = tasks[(idx // (len(nouns) * len(places))) % len(tasks)]
        ref = ref_tpl.format(noun=noun, place=place, task=task)
        alt = alt_tpl.format(noun=noun, place=place, task=task)
        ctx = ctx_tpl.format(noun=noun, place=place, task=task)
        alts = (alt,) if alt != ref else ()
        cases.append(
            EvidenceCase(
                case_id=f"clean-{idx:04d}",
                language=lang,
                reference=ref,
                recognized=ref,
                alternatives=alts,
                terms=ev_terms,
                context=ctx,
            )
        )
        word_total += len(normalize_mixed_tokens(ref))
        idx += 1
    return cases


def _ceiling_check(cases: list[EvidenceCase]) -> dict[str, Any]:
    """ARCH_SPEC 5.4.1: measure what fraction of ASR errors actually appear in any signal."""
    total_errors = 0
    in_alt = 0
    in_terms = 0
    in_ctx = 0
    in_any = 0

    for c in cases:
        ref_t = normalize_mixed_tokens(c.reference)
        rec_t = normalize_mixed_tokens(c.recognized)
        matched, _, _, _ = _align_ref_matches(ref_t, rec_t)
        alt_tokens = {tok for alt in c.alternatives for tok in normalize_mixed_tokens(alt)}
        term_tokens = {tok for t in c.terms if t.status == "active" for tok in normalize_mixed_tokens(t.target)}
        ctx_tokens = set(normalize_mixed_tokens(c.context))
        for tok, ok in zip(ref_t, matched):
            if ok:
                continue
            total_errors += 1
            a = tok in alt_tokens
            t = tok in term_tokens
            x = tok in ctx_tokens
            in_alt += int(a)
            in_terms += int(t)
            in_ctx += int(x)
            in_any += int(a or t or x)

    def _ratio(num: int) -> float | None:
        return round(num / total_errors, 6) if total_errors > 0 else None

    union_rate = _ratio(in_any)
    return {
        "total_error_tokens": total_errors,
        "in_alternatives": in_alt,
        "in_terms": in_terms,
        "in_context": in_ctx,
        "in_any_signal": in_any,
        "alternatives_ceiling_rate": _ratio(in_alt),
        "terms_ceiling_rate": _ratio(in_terms),
        "context_ceiling_rate": _ratio(in_ctx),
        "union_ceiling_rate": union_rate,
        "meets_25pct_ceiling": bool(union_rate is not None and union_rate >= 0.25),
    }


def _run_ablation_on_group(cases: list[EvidenceCase], *, bootstrap_samples: int = 500) -> dict[str, Any]:
    ablation_results: dict[str, dict[str, Any]] = {}
    per_case_counts: dict[str, list[tuple[int, int, int, int, int, int]]] = {}
    clean_words = sum(len(normalize_mixed_tokens(c.reference)) for c in cases)

    for cfg_name, sigs, min_sigs in ABLATIONS:
        triples: list[tuple[str, str, str]] = []
        counts_list: list[tuple[int, int, int, int, int, int]] = []
        applied_edits = 0
        t0 = perf_counter()

        for c in cases:
            if cfg_name == "none" or not sigs:
                after = c.recognized
            else:
                rev = evidence_reviewer(
                    terms=lambda ts=c.terms: ts,  # type: ignore[misc]
                    context=lambda ctx=c.context: ctx,  # type: ignore[misc]
                    signals=sigs,
                    min_signals=min_sigs,
                )
                req = ReviewRequest(
                    text=c.recognized,
                    alternatives=c.alternatives,
                    context=c.context,
                )
                pair_terms = tuple(
                    ReviewTerm(t.source, t.target, "homophone")
                    for t in c.terms
                    if t.status == "active" and t.source is not None
                )
                outcome = validate_review(c.recognized, rev(req), terms=pair_terms)
                after = outcome.text
                applied_edits += len(outcome.edits)
            triples.append((c.reference, c.recognized, after))
            counts_list.append(_case_word_counts(c.reference, c.recognized, after))

        elapsed_ms = (perf_counter() - t0) * 1000.0
        wl = compute_word_level_metrics(triples, bootstrap_samples=bootstrap_samples, seed=20260401)
        wl["applied_edits"] = applied_edits
        wl["elapsed_ms"] = round(elapsed_ms, 3)
        ablation_results[cfg_name] = wl
        per_case_counts[cfg_name] = counts_list

    # ARCH_SPEC 5.4.6: paired bootstrap 95% CI of dropping each signal from all_min2.
    signal_drop_deltas: dict[str, dict[str, Any]] = {}
    n = len(cases)
    base_counts = per_case_counts["all_min2"]
    for sig, dropped_cfg in (
        ("alternatives", "no_alternatives"),
        ("terms", "no_terms"),
        ("context", "no_context"),
    ):
        drop_counts = per_case_counts[dropped_cfg]
        # Net improvement per utterance = (errors_before - errors_after) = errors removed net of damage.
        diffs = [
            (b[4] - b[5]) - (d[4] - d[5])
            for b, d in zip(base_counts, drop_counts)
        ]
        point = sum(diffs)
        ci_out: dict[str, Any] | None = None
        if n >= 2 and bootstrap_samples > 0:
            rng = random.Random(20260401)
            boots: list[int] = []
            for _ in range(bootstrap_samples):
                boots.append(sum(diffs[rng.randrange(n)] for _ in range(n)))
            boots.sort()
            lo = boots[int(0.025 * (len(boots) - 1))]
            hi = boots[int(0.975 * (len(boots) - 1))]
            ci_out = {"low": lo, "high": hi, "excludes_zero": bool(lo > 0 or hi < 0)}
        signal_drop_deltas[sig] = {
            "net_error_reduction_delta": point,
            "ci95": ci_out,
        }

    return {
        "cases": len(cases),
        "traps": sum(1 for c in cases if c.is_trap),
        "correct_words": clean_words,
        "ceiling": _ceiling_check(cases),
        "ablation": ablation_results,
        "signal_drop_delta_vs_all_min2": signal_drop_deltas,
    }


def _collect_real_engine_cases(
    manifest_path: Path,
    *,
    engine_name: str,
    model: str | None,
    alternatives: int,
    max_clips: int | None,
) -> tuple[list[EvidenceCase], str]:
    """Run a real offline engine on dev/select manifest to capture primary + N-best alternatives."""
    raw_bytes = manifest_path.read_bytes()
    manifest_sha = hashlib.sha256(raw_bytes).hexdigest()
    rows = json.loads(raw_bytes.decode("utf-8"))
    if max_clips is not None:
        rows = rows[:max_clips]

    from local_voice import iter_wav_pcm
    from local_voice_runtime.contracts import RecognitionRequest
    from local_voice_runtime.engines import select_engine

    factory = select_engine(engine_name, model=model, memory_mb=4096)
    engine = factory()
    cases: list[EvidenceCase] = []
    try:
        for idx, row in enumerate(rows):
            wav_path = manifest_path.parent / row["wav"]
            pcm = b"".join(iter_wav_pcm(wav_path, resample=True))
            lang = row.get("language")
            lang_arg = lang if lang in ("en", "zh") else None
            res = engine.run(
                RecognitionRequest(
                    pcm=pcm,
                    start_sample=0,
                    final=True,
                    language=lang_arg,
                    alternatives=alternatives,
                )
            )
            cases.append(
                EvidenceCase(
                    case_id=str(row.get("id", f"real-{idx:04d}")),
                    language=str(lang or "en"),
                    reference=str(row["reference"]),
                    recognized=res.text,
                    alternatives=tuple(res.alternatives),
                    terms=(),
                    context="",
                )
            )
    finally:
        engine.close()
    return cases, manifest_sha


def _commit() -> str | None:
    try:
        done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True)
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    return done.stdout.strip() + ("+changes" if dirty.strip() else "")


def run(
    *,
    real_manifest: Path | None = None,
    engine_name: str = "faster-whisper",
    model: str | None = None,
    alternatives: int = 4,
    max_clips: int | None = None,
    bootstrap_samples: int = 500,
) -> dict[str, Any]:
    real_word_cases = _build_real_word_error_cases()
    clean_control_cases = _build_clean_control_cases(target_words=6200)

    groups: dict[str, Any] = {}
    real_meta: dict[str, Any] | None = None
    if real_manifest is not None:
        real_cases, m_sha = _collect_real_engine_cases(
            real_manifest,
            engine_name=engine_name,
            model=model,
            alternatives=alternatives,
            max_clips=max_clips,
        )
        groups["real_engine_speech"] = _run_ablation_on_group(
            real_cases, bootstrap_samples=bootstrap_samples
        )
        real_meta = {
            "manifest_sha256": m_sha,
            "engine": engine_name,
            "alternatives_requested": alternatives,
            "clips": len(real_cases),
            "clips_with_alternatives": sum(1 for c in real_cases if c.alternatives),
        }

    groups["real_word_errors"] = _run_ablation_on_group(
        real_word_cases, bootstrap_samples=bootstrap_samples
    )
    groups["clean_control"] = _run_ablation_on_group(
        clean_control_cases, bootstrap_samples=bootstrap_samples
    )

    ceiling = {name: grp["ceiling"] for name, grp in groups.items()}
    report: dict[str, Any] = {
        "commit": _commit(),
        "python": platform.python_version(),
        "machine": f"{platform.system()} {platform.machine()}",
        "ceiling": ceiling,
        "groups": groups,
    }
    if real_meta is not None:
        report["real_engine_meta"] = real_meta
    return report


def _format_human(report: dict[str, Any]) -> str:
    lines = [f"Evidence Reviewer C7/C8 Ablation ({report['machine']}, Python {report['python']})"]
    for group_name, grp in report["groups"].items():
        c = grp["ceiling"]
        lines.append(
            f"\n[{group_name}] cases={grp['cases']} words={grp['correct_words']} "
            f"ceiling={c['union_ceiling_rate']} (alt={c['alternatives_ceiling_rate']}, "
            f"terms={c['terms_ceiling_rate']}, ctx={c['context_ceiling_rate']})"
        )
        for cfg_name, _, _ in ABLATIONS:
            row = grp["ablation"][cfg_name]
            lines.append(
                f"  {cfg_name:<18} err_rem={str(row['errors_removed_rate']):<9} "
                f"corr={row['corrected_words']:<4} miss={row['missed_words']:<4} "
                f"dmg={row['damaged_words']:<4} dmg/2k={str(row['damage_rate_per_2000']):<8} "
                f"u95/2k={str(row['damage_rate_per_2000_upper_95']):<8} "
                f"gate={row['meets_damage_gate_95']}"
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", action="store_true", help="Print JSON report")
    parser.add_argument("--real-manifest", type=Path, default=None, help="Optional dev/select manifest for real ASR ablation")
    parser.add_argument("--engine", default="faster-whisper", help="Engine for --real-manifest")
    parser.add_argument("--model", default=None, help="Model path or name for --real-manifest")
    parser.add_argument("--alternatives", type=int, default=4, help="N-best alternatives count for --real-manifest")
    parser.add_argument("--max-clips", type=int, default=None, help="Optional clip cap for --real-manifest")
    parser.add_argument("--bootstrap", type=int, default=500, help="Bootstrap resamples for 95% CI")
    parser.add_argument("--out", type=Path, default=None, help="Optional JSON output file path")
    args = parser.parse_args(argv)

    report = run(
        real_manifest=args.real_manifest,
        engine_name=args.engine,
        model=args.model,
        alternatives=args.alternatives,
        max_clips=args.max_clips,
        bootstrap_samples=args.bootstrap,
    )
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(_format_human(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
