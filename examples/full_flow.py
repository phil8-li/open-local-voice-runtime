#!/usr/bin/env python3
"""End-to-end offline voice runtime example with zero model and zero network.

    python3 examples/full_flow.py --demo    # Fast deterministic run (~0.3 s)
    python3 examples/full_flow.py           # Real-paced demonstration (~3 s)
    python3 examples/full_flow.py --json    # Structured JSON summary (zero local paths)

Demonstrates every layer working together offline:
  1. Offline model readiness (missing -> atomic verify & activate -> ready sha256)
  2. Uninterrupted RecordingSession across view detach/reattach & screen switch, 0..1 audio level
  3. Explicit stop closing the active utterance immediately without waiting for pause detector
  4. Automatic post-utterance review (1.5 s limit) and byte-exact one-step undo/redo
  5. Personal term learning across 2 separate recordings (candidate -> active)
  6. Speaking again with learned phrases + review terms recognized on the first try
  7. Plain-data export and complete erase_all()
"""

from __future__ import annotations

import argparse
from array import array
import json
import math
from pathlib import Path
import sys
import tempfile
import threading
import time

REPO_ROOT = Path(__file__).resolve().parent.parent
if (REPO_ROOT / "local_voice_runtime").is_dir():
    sys.path.insert(0, str(REPO_ROOT))

from local_voice_runtime.contracts import (  # noqa: E402
    SAMPLE_RATE,
    EngineInfo,
    LiveOptions,
    Recognition,
    RecognitionRequest,
    join_transcript,
)
from local_voice_runtime.models import (  # noqa: E402
    activate_model,
    create_manifest,
    model_path,
    model_readiness,
)
from local_voice_runtime.profile import TermProfile  # noqa: E402
from local_voice_runtime.review import ReviewTerm, glossary_reviewer  # noqa: E402
from local_voice_runtime.session import (  # noqa: E402
    Delivery,
    RecordingSession,
    SessionStatus,
    SessionUpdate,
)

FRAME_SAMPLES = 512
MODEL_ID = "demo-compact-asr"
TARGET_DOC = "notes-doc-1"
OTHER_DOC = "notes-doc-2"


class ToneVad:
    """Deterministic frame detector so the example needs no neural VAD package."""

    frame_samples = FRAME_SAMPLES

    def probability(self, frame: bytes) -> float:
        samples = array("h")
        samples.frombytes(frame)
        return 1.0 if max((abs(s) for s in samples), default=0) >= 500 else 0.0

    def reset(self) -> None:
        pass


class DemoPhraseEngine:
    """Stand-in offline engine that reads its vocabulary from an activated model store and honors phrases."""

    info = EngineInfo("demo-standin", phrases=True)

    def __init__(self, verified_model_dir: Path) -> None:
        vocab_path = verified_model_dir / "vocab.json"
        self._vocab: dict[str, list[str]] = json.loads(vocab_path.read_text(encoding="utf-8"))

    def run(self, request: RecognitionRequest) -> Recognition:
        samples = array("h")
        samples.frombytes(request.pcm)
        # Each voiced frame encodes a sentence ID in sample[0] (10001, 10002, 10003).
        marker = 0
        for val in samples:
            if 10000 <= val <= 10010:
                marker = val
                break
        if marker == 0:
            return Recognition("")
        words = list(self._vocab.get(str(marker), ()))
        if not words:
            return Recognition("")
        # Grow partial text progressively with audio length; return full text on final.
        if not request.final:
            n_frames = max(1, len(samples) // FRAME_SAMPLES)
            count = min(len(words), max(1, n_frames // 2))
            words = words[:count]
        text = join_transcript(words)
        # Honor active personal phrases from request.phrases (simulating on-device phrase biasing).
        if "DeltaEcho" in request.phrases:
            text = text.replace("delta echo", "DeltaEcho")
        return Recognition(text)

    def close(self) -> None:
        pass


def _voiced_frame(marker: int, amplitude: int = 8000) -> bytes:
    buf = array(
        "h",
        (
            round(amplitude * math.sin(2.0 * math.pi * 240.0 * n / SAMPLE_RATE))
            for n in range(FRAME_SAMPLES)
        ),
    )
    buf[0] = marker
    if sys.byteorder == "big":
        buf.byteswap()
    return buf.tobytes()


def _silence_frame() -> bytes:
    return bytes(FRAME_SAMPLES * 2)


def _feed_paced(session: RecordingSession, frame: bytes, *, demo: bool) -> None:
    session.feed(frame)
    if not demo:
        time.sleep(FRAME_SAMPLES / SAMPLE_RATE)


def run_full_flow(*, demo: bool = True, emit_logs: bool = True) -> dict[str, object]:
    def log(stage: str, message: str) -> None:
        if emit_logs:
            print(f"[{stage:<8}] {message}", flush=True)

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        store_root = tmp / "model-registry"
        download_dir = tmp / "downloaded-model"
        download_dir.mkdir()
        vocab = {
            "10001": ["we", "deployed", "the", "alpha", "beta", "cluster", "after", "local", "checks"],
            "10002": ["check", "delta", "echo", "pipeline", "logs", "before", "shipping"],
            "10003": ["verify", "delta", "echo", "pipeline", "metrics", "after", "startup"],
        }
        (download_dir / "vocab.json").write_bytes(json.dumps(vocab).encode("utf-8"))
        (download_dir / "weights.bin").write_bytes(b"standin-offline-weights-v1")

        # Stage 1: Offline model readiness & atomic verify-and-activate (F2, F3, F4)
        before_ready = model_readiness(store_root, MODEL_ID)
        log("model", f"initial readiness={before_ready.state} hash_verified={before_ready.hash_verified}")

        manifest = create_manifest(
            download_dir,
            id=MODEL_ID,
            revision="v1.0",
            engine="demo-standin",
            format="json-vocab",
            license="MIT",
            min_memory_mb=64,
        )
        activate_model(store_root, download_dir, manifest)
        after_ready = model_readiness(store_root, MODEL_ID, deep=True)
        verified_dir = model_path(store_root, MODEL_ID, deep=True)
        log(
            "model",
            f"activated readiness={after_ready.state} checked={after_ready.checked} "
            f"hash_verified={after_ready.hash_verified} total_bytes={after_ready.total_bytes}",
        )

        # Stage 2: Uninterrupted session + view switch + 0..1 level + explicit stop + review/undo
        delivered: list[dict[str, object]] = []
        revised: list[dict[str, object]] = []
        statuses: list[SessionStatus] = []
        view1_updates: list[SessionUpdate] = []
        view2_updates: list[SessionUpdate] = []
        view1_partial = threading.Event()
        commit0_done = threading.Event()

        def on_deliver(item: Delivery) -> bool:
            delivered.append(
                {
                    "recording_id": item.recording_id,
                    "index": item.commit.index,
                    "target": item.target,
                    "text": item.display_text,
                }
            )
            if item.commit.index == 0:
                commit0_done.set()
            return True

        def on_revise(item: Delivery) -> bool:
            revised.append(
                {
                    "recording_id": item.recording_id,
                    "index": item.commit.index,
                    "target": item.target,
                    "text": item.display_text,
                }
            )
            return True

        def on_view1(update: SessionUpdate) -> None:
            view1_updates.append(update)
            if update.kind == "partial":
                view1_partial.set()

        def on_view2(update: SessionUpdate) -> None:
            view2_updates.append(update)

        initial_terms = (ReviewTerm("alpha beta", "AlphaBeta", "homophone"),)
        opts = LiveOptions(
            partials=True,
            first_partial_ms=64,
            partial_interval_ms=64,
            speculate_ms=64,
            endpoint_ms=500,
        )
        session1 = RecordingSession(
            lambda: DemoPhraseEngine(verified_dir),
            target=TARGET_DOC,
            deliver=on_deliver,
            deliver_when="committed",
            revise=on_revise,
            on_status=statuses.append,
            reviewer=glossary_reviewer(initial_terms),
            review_timeout_ms=1500,
            review_terms=initial_terms,
            vad=ToneVad(),
            options=opts,
            recording_id="rec-1",
        )

        # Attach view-1 and speak utterance 1
        snap1, view1_id = session1.attach(on_view1)
        for _ in range(6):
            _feed_paced(session1, _voiced_frame(10001), demo=demo)
        view1_partial.wait(timeout=5.0)
        peak_level = max([s.level for s in statuses] + [session1.status().level])
        log("session", f"view-1 attached seq={snap1.seq} partial_received={view1_partial.is_set()} peak_level={peak_level:.2f}")

        # Detach view-1 (0 views attached) & simulate user switching UI to notes-doc-2 while speech continues
        session1.detach(view1_id)
        headless_status = session1.status()
        log(
            "headless",
            f"switched UI to {OTHER_DOC}; recording continues for target={headless_status.target} "
            f"state={headless_status.state} attached_views={headless_status.attached_views} elapsed_ms={headless_status.elapsed_ms}",
        )

        # Finish utterance 1 via silence while 0 views are attached
        for _ in range(20):
            _feed_paced(session1, _silence_frame(), demo=demo)
        commit0_done.wait(timeout=5.0)

        # Begin utterance 2 while still headless, then attach view-2 late
        for _ in range(6):
            _feed_paced(session1, _voiced_frame(10002), demo=demo)
        snap2, view2_id = session1.attach(on_view2)
        view2_initial_speech = [c for c in snap2.commits if c.kind == "speech"]
        log("reattach", f"view-2 attached late at seq={snap2.seq} existing_speech_commits={len(view2_initial_speech)} target={snap2.target}")

        # Stage 3: Explicit stop closes utterance 2 immediately (no trailing silence wait!)
        t_stop = time.monotonic()
        report1 = session1.stop(timeout=5.0)
        stop_ms = round((time.monotonic() - t_stop) * 1000.0, 2)
        session1.detach(view2_id)
        log("stop", f"explicit stop state={report1.state} commits={report1.commits} elapsed_stop_ms={stop_ms}")

        # Stage 4: Review + one-step byte-exact undo/redo
        final_snap = session1.snapshot()
        reviewed_by_id = {r.utterance_id: r for r in final_snap.reviews}
        first_speech_idx = next(c.index for c in final_snap.commits if c.kind == "speech")
        reviewed_snap = reviewed_by_id[str(first_speech_idx)]
        undone_snap = session1.undo(first_speech_idx)
        redone_snap = session1.redo(first_speech_idx)
        log("review", f"raw={reviewed_snap.raw_text!r} -> reviewed={reviewed_snap.display_text!r}")
        log("undo", f"after undo={undone_snap.display_text!r} (exact_raw={undone_snap.display_text == reviewed_snap.raw_text})")

        # Verify monotonic sequences & zero lost/repeated commits on view-2
        view2_seqs = [u.seq for u in view2_updates]
        view2_monotonic = all(view2_seqs[i] < view2_seqs[i + 1] for i in range(len(view2_seqs) - 1))
        speech_commits_rec1 = [c for c in final_snap.commits if c.kind == "speech"]
        all_targets_fixed = (
            all(d["target"] == TARGET_DOC for d in delivered)
            and all(u.target == TARGET_DOC for u in view1_updates + view2_updates)
        )

        # Stage 5: Personal term learning across 2 separate recordings (D1-D5)
        profile = TermProfile("demo-profile")
        now = 1_700_000_000_000
        learn1 = profile.learn(
            "rec-1",
            "check delta echo pipeline logs before shipping",
            "check DeltaEcho pipeline logs before shipping",
            now=now,
        )
        phrases_after_1 = profile.phrases(context="pipeline", now=now + 100)
        learn2 = profile.learn(
            "rec-2",
            "restart delta echo worker pool after release",
            "restart DeltaEcho worker pool after release",
            now=now + 2000,
        )
        phrases_after_2 = profile.phrases(context="pipeline", now=now + 2100)
        profile_review_terms = profile.review_terms()
        log("profile", f"rec-1={list(learn1)} phrases={list(phrases_after_1)} -> rec-2={list(learn2)} phrases={list(phrases_after_2)}")

        # Stage 6: Speak again (recording 3) with learned phrases & review terms
        delivered_rec3: list[dict[str, object]] = []
        opts_rec3 = LiveOptions(
            partials=True,
            first_partial_ms=64,
            partial_interval_ms=64,
            speculate_ms=64,
            endpoint_ms=500,
            phrases=phrases_after_2,
        )
        session3 = RecordingSession(
            lambda: DemoPhraseEngine(verified_dir),
            target=TARGET_DOC,
            deliver=lambda item: (
                delivered_rec3.append({"index": item.commit.index, "target": item.target, "text": item.display_text})
                or True
            ),
            reviewer=glossary_reviewer(profile_review_terms),
            review_timeout_ms=1500,
            review_terms=profile_review_terms,
            vad=ToneVad(),
            options=opts_rec3,
            recording_id="rec-3",
        )
        for _ in range(6):
            _feed_paced(session3, _voiced_frame(10003), demo=demo)
        report3 = session3.stop(timeout=5.0)
        rec3_text = delivered_rec3[0]["text"] if delivered_rec3 else ""
        log("rec-3", f"spoken with learned profile -> {rec3_text!r} (state={report3.state})")

        # Stage 7: Plain-data export & erase_all (D5/D6)
        exported_obj = json.loads(profile.export())
        profile.erase_all()
        erased_count = len(profile.list())
        log("erase", f"exported_terms={len(exported_obj['terms'])} after_erase_all={erased_count}")

        return {
            "offline_model": {
                "initial_state": before_ready.state,
                "activated_state": after_ready.state,
                "checked": after_ready.checked,
                "hash_verified": after_ready.hash_verified,
                "total_bytes": after_ready.total_bytes,
                "min_memory_mb": after_ready.min_memory_mb,
            },
            "session": {
                "target": TARGET_DOC,
                "switched_screen": OTHER_DOC,
                "all_targets_fixed": all_targets_fixed,
                "peak_level": round(peak_level, 4),
                "headless_attached_views": headless_status.attached_views,
                "headless_state": headless_status.state,
                "view2_initial_commits": len(view2_initial_speech),
                "view2_monotonic_seqs": view2_monotonic,
                "rec1_speech_commits": [c.text for c in speech_commits_rec1],
                "delivered_count": len(delivered),
                "delivered_texts": [d["text"] for d in delivered],
                "revised_texts": [r["text"] for r in revised],
                "stop_state": report1.state,
            },
            "review": {
                "raw_text": reviewed_snap.raw_text,
                "reviewed_text": reviewed_snap.display_text,
                "undone_text": undone_snap.display_text,
                "redone_text": redone_snap.display_text,
                "undo_restored_exact_raw": undone_snap.display_text == reviewed_snap.raw_text,
            },
            "profile": {
                "learn_rec1": list(learn1),
                "phrases_after_rec1": list(phrases_after_1),
                "learn_rec2": list(learn2),
                "phrases_after_rec2": list(phrases_after_2),
                "review_terms_count": len(profile_review_terms),
                "rec3_recognized_text": rec3_text,
                "rec3_contains_learned_term": "DeltaEcho" in str(rec3_text),
                "exported_terms_count": len(exported_obj["terms"]),
                "terms_after_erase_all": erased_count,
            },
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--demo", action="store_true", help="fast deterministic run without real-time pacing")
    parser.add_argument("--json", action="store_true", help="emit structured JSON summary only")
    args = parser.parse_args()

    summary = run_full_flow(demo=args.demo or args.json, emit_logs=not args.json)
    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
