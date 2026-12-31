#!/usr/bin/env python3
"""Synthetic coverage benchmark for personal-terms profile (Goal 5 / D8): with vs without profile.

    python3 bench_profile.py         # Human-readable summary table
    python3 bench_profile.py --json  # Structured JSON (counts and rates only, never transcript text)

NOTE: This script measures synthetic phrase-routing and glossary coverage using an oracle phrase
simulator (NOT real ASR acoustic recognition accuracy). Real speech recognition accuracy with
personal phrases requires running ``bench_live.py`` on real audio with an engine supporting phrases.

No transcript text, personal terms, or local paths appear in JSON output.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import platform
import re
import subprocess
from time import perf_counter

from bench_wer_cer import corpus_mixed_error_rate
from local_voice_runtime.profile import TermProfile
from local_voice_runtime.review import ReviewRequest, glossary_reviewer, validate_review


@dataclass(frozen=True)
class _PersonalTermSpec:
    term_id: str
    language: str  # "en" | "zh" | "mixed"
    origin: str  # "learned" | "manual"
    misrecognized: str
    target: str
    train_1: tuple[str, str] | None  # (recognized, edited) for origin == "learned"
    train_2: tuple[str, str] | None
    eval_utterances: tuple[tuple[str, str, str], ...]  # (context, raw_asr, reference)


@dataclass(frozen=True)
class _ControlCase:
    case_id: str
    language: str
    context: str
    text: str  # Clean / protected reference that must remain untouched


_PERSONAL_TERMS: tuple[_PersonalTermSpec, ...] = (
    _PersonalTermSpec(
        "en_01",
        "en",
        "learned",
        "alpha beta",
        "AlphaBeta",
        ("deploy alpha beta cluster now", "deploy AlphaBeta cluster now"),
        ("check alpha beta logs today", "check AlphaBeta logs today"),
        (
            ("cluster deploy", "we restarted the alpha beta cluster after testing", "we restarted the AlphaBeta cluster after testing"),
            ("logs status", "please inspect alpha beta logs before merging", "please inspect AlphaBeta logs before merging"),
        ),
    ),
    _PersonalTermSpec(
        "en_02",
        "en",
        "learned",
        "delta echo",
        "DeltaEcho",
        ("launch delta echo pipeline now", "launch DeltaEcho pipeline now"),
        ("debug delta echo worker today", "debug DeltaEcho worker today"),
        (
            ("pipeline worker", "the delta echo pipeline finished cleanly", "the DeltaEcho pipeline finished cleanly"),
            ("worker queue", "route jobs through delta echo worker pool", "route jobs through DeltaEcho worker pool"),
        ),
    ),
    _PersonalTermSpec(
        "en_03",
        "en",
        "learned",
        "micro kernal",
        "MicroKernel",
        ("build micro kernal module now", "build MicroKernel module now"),
        ("profile micro kernal latency today", "profile MicroKernel latency today"),
        (
            ("module build", "compile the micro kernal module with release flags", "compile the MicroKernel module with release flags"),
            ("latency trace", "measure micro kernal latency across five runs", "measure MicroKernel latency across five runs"),
        ),
    ),
    _PersonalTermSpec(
        "en_04",
        "en",
        "learned",
        "hyper graph",
        "HyperGraph",
        ("query hyper graph index now", "query HyperGraph index now"),
        ("rebuild hyper graph edges today", "rebuild HyperGraph edges today"),
        (
            ("index query", "run the hyper graph index query on shard two", "run the HyperGraph index query on shard two"),
            ("edges memory", "compact hyper graph edges during idle time", "compact HyperGraph edges during idle time"),
        ),
    ),
    _PersonalTermSpec(
        "en_05",
        "en",
        "learned",
        "vector store",
        "VectorStore",
        ("sync vector store shard now", "sync VectorStore shard now"),
        ("backup vector store snapshot today", "backup VectorStore snapshot today"),
        (
            ("shard sync", "verify the vector store shard after recovery", "verify the VectorStore shard after recovery"),
            ("snapshot backup", "export vector store snapshot to local disk", "export VectorStore snapshot to local disk"),
        ),
    ),
    _PersonalTermSpec(
        "en_06",
        "en",
        "learned",
        "meta data",
        "MetaData",
        ("parse meta data header now", "parse MetaData header now"),
        ("validate meta data schema today", "validate MetaData schema today"),
        (
            ("header parse", "the meta data header passed schema checks", "the MetaData header passed schema checks"),
            ("schema table", "update meta data schema before release", "update MetaData schema before release"),
        ),
    ),
    _PersonalTermSpec(
        "en_07",
        "en",
        "learned",
        "auto scale",
        "AutoScale",
        ("enable auto scale policy now", "enable AutoScale policy now"),
        ("tune auto scale limits today", "tune AutoScale limits today"),
        (
            ("policy limits", "the auto scale policy handled peak traffic", "the AutoScale policy handled peak traffic"),
            ("limits cluster", "adjust auto scale limits for overnight jobs", "adjust AutoScale limits for overnight jobs"),
        ),
    ),
    _PersonalTermSpec(
        "en_08",
        "en",
        "learned",
        "packet flow",
        "PacketFlow",
        ("trace packet flow buffer now", "trace PacketFlow buffer now"),
        ("monitor packet flow queue today", "monitor PacketFlow queue today"),
        (
            ("buffer trace", "capture packet flow buffer metrics every minute", "capture PacketFlow buffer metrics every minute"),
            ("queue stats", "the packet flow queue stayed well under capacity", "the PacketFlow queue stayed well under capacity"),
        ),
    ),
    _PersonalTermSpec(
        "en_09",
        "en",
        "learned",
        "tensor grid",
        "TensorGrid",
        ("schedule tensor grid batch now", "schedule TensorGrid batch now"),
        ("allocate tensor grid cache today", "allocate TensorGrid cache today"),
        (
            ("batch schedule", "dispatch the tensor grid batch to local worker", "dispatch the TensorGrid batch to local worker"),
            ("cache memory", "flush tensor grid cache between benchmarks", "flush TensorGrid cache between benchmarks"),
        ),
    ),
    _PersonalTermSpec(
        "en_10",
        "en",
        "learned",
        "stream sync",
        "StreamSync",
        ("start stream sync session now", "start StreamSync session now"),
        ("verify stream sync offset today", "verify StreamSync offset today"),
        (
            ("session offset", "confirm stream sync offset after reconnect", "confirm StreamSync offset after reconnect"),
            ("session audio", "keep stream sync session active while switching tabs", "keep StreamSync session active while switching tabs"),
        ),
    ),
    _PersonalTermSpec(
        "en_11",
        "en",
        "learned",
        "signal buss",
        "SignalBus",
        ("attach signal buss handler now", "attach SignalBus handler now"),
        ("flush signal buss events today", "flush SignalBus events today"),
        (
            ("handler events", "register the signal buss handler before startup", "register the SignalBus handler before startup"),
            ("events queue", "drain signal buss events during clean shutdown", "drain SignalBus events during clean shutdown"),
        ),
    ),
    _PersonalTermSpec(
        "zh_01",
        "zh",
        "learned",
        "西统",
        "系统",
        ("检查本地西统状态", "检查本地系统状态"),
        ("备份这个西统配置", "备份这个系统配置"),
        (
            ("备份 状态", "我们需要检查本地西统状态是否正常", "我们需要检查本地系统状态是否正常"),
            ("配置 备份", "请在升级前备份西统配置文件", "请在升级前备份系统配置文件"),
        ),
    ),
    _PersonalTermSpec(
        "zh_02",
        "zh",
        "learned",
        "福吴",
        "服务",
        ("重启本地福吴进程", "重启本地服务进程"),
        ("查看福吴运行日志", "查看服务运行日志"),
        (
            ("重启 进程", "测试完成后重启本地福吴进程", "测试完成后重启本地服务进程"),
            ("运行 日志", "先查看福吴运行日志再定位问题", "先查看服务运行日志再定位问题"),
        ),
    ),
    _PersonalTermSpec(
        "zh_03",
        "zh",
        "manual",
        "数剧库",
        "数据库",
        None,
        None,
        (
            ("版本 更新", "升级数剧库版本后查询速度更快了", "升级数据库版本后查询速度更快了"),
            ("备份 恢复", "测试数剧库备份恢复流程是否可靠", "测试数据库备份恢复流程是否可靠"),
        ),
    ),
    _PersonalTermSpec(
        "zh_04",
        "zh",
        "manual",
        "编艺器",
        "编译器",
        None,
        None,
        (
            ("警告 信息", "清理所有编艺器警告信息再提交", "清理所有编译器警告信息再提交"),
            ("优化 延迟", "新版本编艺器明显降低了构建耗时", "新版本编译器明显降低了构建耗时"),
        ),
    ),
    _PersonalTermSpec(
        "zh_05",
        "zh",
        "manual",
        "算发库",
        "算法库",
        None,
        None,
        (
            ("语音 延迟", "新版本算发库明显降低了识别延迟", "新版本算法库明显降低了识别延迟"),
            ("对比 效果", "在离线集上对比两种算发库效果", "在离线集上对比两种算法库效果"),
        ),
    ),
    _PersonalTermSpec(
        "mixed_01",
        "mixed",
        "learned",
        "伟 service",
        "微Service",
        ("部署新的伟 service 模块", "部署新的微Service 模块"),
        ("监控伟 service 内存占用", "监控微Service 内存占用"),
        (
            ("部署 模块", "今天上线了两个伟 service 模块", "今天上线了两个微Service 模块"),
            ("内存 监控", "持续监控伟 service 内存占用情况", "持续监控微Service 内存占用情况"),
        ),
    ),
    _PersonalTermSpec(
        "mixed_02",
        "mixed",
        "learned",
        "云段 api",
        "云端API",
        ("断开所有云段 api 连接", "断开所有云端API 连接"),
        ("验证无云段 api 依赖", "验证无云端API 依赖"),
        (
            ("断开 连接", "离线模式不会调用任何云段 api 接口", "离线模式不会调用任何云端API 接口"),
            ("验证 依赖", "测试确认完全没有云段 api 依赖", "测试确认完全没有云端API 依赖"),
        ),
    ),
    _PersonalTermSpec(
        "mixed_03",
        "mixed",
        "learned",
        "数剧 pipe line",
        "数据Pipeline",
        ("修复数剧 pipe line 卡顿", "修复数据Pipeline 卡顿"),
        ("压测数剧 pipe line 吞吐", "压测数据Pipeline 吞吐"),
        (
            ("修复 卡顿", "重构之后数剧 pipe line 不再卡顿", "重构之后数据Pipeline 不再卡顿"),
            ("压测 吞吐", "继续压测数剧 pipe line 吞吐表现", "继续压测数据Pipeline 吞吐表现"),
        ),
    ),
    _PersonalTermSpec(
        "mixed_04",
        "mixed",
        "learned",
        "开元 node",
        "开源Node",
        ("测试开元 node 扩展包", "测试开源Node 扩展包"),
        ("打包开元 node 运行时", "打包开源Node 运行时"),
        (
            ("测试 扩展包", "本地验证开元 node 扩展包体积", "本地验证开源Node 扩展包体积"),
            ("打包 运行时", "发布前打包开元 node 运行时模块", "发布前打包开源Node 运行时模块"),
        ),
    ),
)

_CONTROL_CASES: tuple[_ControlCase, ...] = (
    _ControlCase("ctrl_01", "en", "build", "the build will fail if tests do not pass"),
    _ControlCase("ctrl_02", "en", "budget", "we saved $450 and 12.5% on May 3"),
    _ControlCase("ctrl_03", "en", "negation", "do not ship the release without checking three times"),
    _ControlCase("ctrl_04", "en", "numbers", "latency dropped from 500 ms to 280 ms in 2026"),
    _ControlCase("ctrl_05", "zh", "数字", "今天一共测试了三百二十个样本没有报错"),
    _ControlCase("ctrl_06", "zh", "否定", "不要修改任何数字或者否定词"),
    _ControlCase("ctrl_07", "mixed", "control", "confirm that 24 tests fail not zero on purpose"),
    _ControlCase("ctrl_08", "en", "ordinary", "if the network checks fail we keep working offline"),
)


def _simulate_engine_with_phrases(raw_asr: str, misrecognized: str, target: str, phrases: tuple[str, ...]) -> str:
    """Simulate phrase biasing: if target is in the active phrase prompt, engine recognizes target."""
    if target in phrases:
        return re.sub(re.escape(misrecognized), target, raw_asr, flags=re.IGNORECASE)
    return raw_asr


def _eval_mode(
    profile: TermProfile,
    *,
    use_phrases: bool,
    use_review: bool,
    now: int,
) -> dict[str, object]:
    review_terms = profile.review_terms() if use_review else ()
    reviewer = glossary_reviewer(review_terms) if review_terms else None

    pairs_all: list[tuple[str, str]] = []
    by_lang: dict[str, list[tuple[str, str]]] = {"en": [], "zh": [], "mixed": []}
    term_hits = 0
    term_total = 0
    control_damaged = 0
    control_phrases_passed = 0
    elapsed_ms: list[float] = []

    for spec in _PERSONAL_TERMS:
        for ctx, raw_asr, ref in spec.eval_utterances:
            t0 = perf_counter()
            phrases = profile.phrases(context=ctx, now=now) if use_phrases else ()
            hyp = _simulate_engine_with_phrases(raw_asr, spec.misrecognized, spec.target, phrases) if use_phrases else raw_asr
            if reviewer is not None:
                hyp = validate_review(hyp, reviewer(ReviewRequest(hyp))).text
            elapsed_ms.append((perf_counter() - t0) * 1000.0)

            term_total += 1
            if spec.target in hyp:
                term_hits += 1
            pairs_all.append((ref, hyp))
            by_lang[spec.language].append((ref, hyp))

    for ctrl in _CONTROL_CASES:
        t0 = perf_counter()
        phrases = profile.phrases(context=ctrl.context, now=now) if use_phrases else ()
        if phrases:
            control_phrases_passed += 1
        hyp = ctrl.text
        if reviewer is not None:
            hyp = validate_review(hyp, reviewer(ReviewRequest(hyp))).text
        elapsed_ms.append((perf_counter() - t0) * 1000.0)
        if hyp != ctrl.text:
            control_damaged += 1
        pairs_all.append((ctrl.text, hyp))
        by_lang[ctrl.language].append((ctrl.text, hyp))

    pooled = corpus_mixed_error_rate(pairs_all)
    lang_rates = {lang: round(corpus_mixed_error_rate(items).rate, 4) for lang, items in by_lang.items()}
    recall = round(term_hits / term_total, 4) if term_total else 0.0
    elapsed_sorted = sorted(elapsed_ms)
    p95 = round(elapsed_sorted[min(len(elapsed_sorted) - 1, int(len(elapsed_sorted) * 0.95))], 4)
    return {
        "utterances": len(pairs_all),
        "personal_term_occurrences": term_total,
        "personal_term_hits": term_hits,
        "personal_term_coverage": recall,
        "error_rate": round(pooled.rate, 4),
        "error_rate_by_language": lang_rates,
        "control_utterances": len(_CONTROL_CASES),
        "control_phrases_passed": control_phrases_passed,
        "control_damaged": control_damaged,
        "p95_overhead_ms": p95,
    }


def _git_commit() -> str | None:
    try:
        return subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], text=True).strip()
    except Exception:
        return None


def run_benchmark() -> dict[str, object]:
    profile = TermProfile("bench-profile-d8")
    now = 1_700_000_000_000

    # Train 2 separate recordings per learned term (D2 promotion) + manual vocabulary (D5)
    promoted = 0
    manual_added = 0
    for idx, spec in enumerate(_PERSONAL_TERMS):
        if spec.origin == "manual":
            profile.add(spec.target, None, now=now + idx * 100)
            manual_added += 1
        else:
            assert spec.train_1 is not None and spec.train_2 is not None
            r1 = profile.learn("train-rec-1", spec.train_1[0], spec.train_1[1], now=now + idx * 100)
            r2 = profile.learn("train-rec-2", spec.train_2[0], spec.train_2[1], now=now + 10_000 + idx * 100)
            if "promoted" in r2:
                promoted += 1
            assert "learned" in r1, (spec.term_id, r1)

    # Also train a single-word ordinary trap ('fail' -> 'file') to verify zero clean-text damage
    profile.learn("train-rec-1", "open the fail carefully now", "open the file carefully now", now=now + 20_000)
    profile.learn("train-rec-2", "save the fail carefully now", "save the file carefully now", now=now + 30_000)

    eval_now = now + 60_000
    baseline = _eval_mode(profile, use_phrases=False, use_review=False, now=eval_now)
    review_only = _eval_mode(profile, use_phrases=False, use_review=True, now=eval_now)
    phrases_and_review = _eval_mode(profile, use_phrases=True, use_review=True, now=eval_now)

    return {
        "benchmark": "personal_terms_profile_d8",
        "mode": "synthetic_oracle_coverage",
        "disclaimer": "Synthetic phrase-routing and glossary coverage check; not measured real-speech ASR accuracy.",
        "measured_real_asr_target_proven": False,
        "commit": _git_commit(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "profile_stats": {
            "trained_terms": len(_PERSONAL_TERMS),
            "promoted_from_edits": promoted,
            "manual_added": manual_added,
            "active_total": len(profile.evidence_terms()),
            "review_always_terms": len(profile.review_terms()),
            "active_phrases": len(profile.phrases(now=eval_now)),
        },
        "baseline_without_profile": baseline,
        "with_profile_review_only": review_only,
        "with_profile_phrases_and_review": phrases_and_review,
        "synthetic_oracle_coverage_at_least_95pct": (
            phrases_and_review["personal_term_coverage"] >= 0.95  # type: ignore[operator]
            and phrases_and_review["control_damaged"] == 0
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Synthetic coverage benchmark for personal terms profile.")
    parser.add_argument("--json", action="store_true", help="Emit JSON summary (no transcript text).")
    args = parser.parse_args()

    result = run_benchmark()
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        b = result["baseline_without_profile"]
        ro = result["with_profile_review_only"]
        pr = result["with_profile_phrases_and_review"]
        print("Personal Terms Profile Synthetic Oracle Coverage Benchmark (D8)")
        print("  NOTE: Synthetic phrase-routing + glossary coverage only; NOT measured real-speech ASR accuracy.")
        print(f"  Trained terms: {result['profile_stats']['trained_terms']} (promoted_from_edits: {result['profile_stats']['promoted_from_edits']}, manual: {result['profile_stats']['manual_added']}, review_always: {result['profile_stats']['review_always_terms']})")  # type: ignore[index]
        print(f"  Baseline (no profile):        coverage={b['personal_term_coverage']*100:5.1f}%  err={b['error_rate']*100:5.2f}%  damaged={b['control_damaged']}")  # type: ignore[index]
        print(f"  Profile (review only):        coverage={ro['personal_term_coverage']*100:5.1f}%  err={ro['error_rate']*100:5.2f}%  damaged={ro['control_damaged']}")  # type: ignore[index]
        print(f"  Profile (phrases + review):   coverage={pr['personal_term_coverage']*100:5.1f}%  err={pr['error_rate']*100:5.2f}%  damaged={pr['control_damaged']}")  # type: ignore[index]
        print(f"  Synthetic >=95% & 0 dmg:      {result['synthetic_oracle_coverage_at_least_95pct']} (real ASR target proven: {result['measured_real_asr_target_proven']})")
    return 0 if result["synthetic_oracle_coverage_at_least_95pct"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
