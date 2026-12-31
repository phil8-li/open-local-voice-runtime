"""Live, crash-safe speech sessions on any local engine. The core needs only the standard library.

    from local_voice_runtime import LiveSession, select_engine

    with LiveSession(select_engine(), on_event=print) as session:
        for pcm in microphone:          # mono 16 kHz PCM16 bytes from the host
            session.feed(pcm)

Names load on first use, so importing this package never imports a model runtime.
"""
from __future__ import annotations

from importlib import import_module

from . import contracts
from .contracts import *  # noqa: F403

_LAZY = {
    "LiveSession": "live", "LiveReport": "live",
    "EngineHost": "host",
    "PcmNormalizer": "audio", "AudioReader": "audio", "open_audio": "audio",
    "Journal": "journal", "Spool": "journal", "JournalError": "journal",
    "transcribe_file": "files",
    "EnergyVad": "vad", "SileroVad": "vad", "select_vad": "vad",
    "SegmentEngine": "engines", "select_engine": "engines", "probe_engines": "engines",
    "QwenMlxEngine": "mlx_qwen",
    "SherpaOnnxEngine": "sherpa_onnx", "SherpaStreamingDecoder": "sherpa_onnx",
    "format_transcript_display": "display", "join_punctuation": "display",
    "TranscriptDisplaySession": "display",
    "map_raw_to_display": "display", "map_display_to_raw": "display",
    "to_code_point_offset": "display", "to_utf16_offset": "display",
    "DisplaySegment": "display", "TranscriptDisplay": "display", "SettledDisplay": "display",
    "DisplaySpan": "display", "DisplayAmbiguity": "display", "DisplayMapping": "display",
    "DisplayRange": "display", "DisplayTimeRange": "display",
    "TranscriptDisplayPushResult": "display", "TranscriptDisplayState": "display",
    "ReviewController": "review", "ReviewEdit": "review", "ReviewErrorCode": "review",
    "ReviewKind": "review", "ReviewOutcome": "review", "ReviewRejection": "review",
    "ReviewRequest": "review", "ReviewSnapshot": "review", "ReviewState": "review",
    "ReviewTerm": "review", "Reviewer": "review",
    "glossary_reviewer": "review", "load_review_terms": "review", "validate_review": "review",
    "Delivery": "session", "LockReason": "session", "RecordingSession": "session",
    "SessionHub": "session", "SessionSnapshot": "session", "SessionState": "session",
    "SessionStatus": "session", "SessionUpdate": "session", "UpdateKind": "session",
    "DisplayHints": "profile", "FileProfileStore": "profile", "LearnReason": "profile",
    "MAX_CONTEXT_WORDS": "profile", "MAX_PHRASES": "profile", "MAX_PHRASE_CHARS": "profile",
    "MAX_PROFILE_TERMS": "profile", "MAX_TERM_CHARS": "profile", "MAX_TERM_UNITS": "profile",
    "NumberStyle": "profile", "PROFILE_VERSION": "profile", "ProfileStore": "profile",
    "ProfileTerm": "profile", "PunctuationStyle": "profile", "TermMode": "profile",
    "TermProfile": "profile", "TermStatus": "profile",
    "are_similar_sounding": "profile", "sound_key": "profile",
    "ALL_SIGNALS": "evidence", "Signal": "evidence",
    "compose_reviewers": "evidence", "evidence_reviewer": "evidence",
    "MANIFEST_VERSION": "models", "MAX_FILE_PATH_BYTES": "models",
    "MAX_MANIFEST_BYTES": "models", "MAX_MANIFEST_FILES": "models",
    "ModelCheckMode": "models", "ModelError": "models", "ModelErrorCode": "models",
    "ModelFile": "models", "ModelManifest": "models", "ModelReadiness": "models",
    "ModelRequirements": "models", "ModelState": "models",
    "activate_model": "models", "create_manifest": "models", "current_platform": "models",
    "manifest_digest": "models", "model_path": "models", "model_readiness": "models",
    "parse_manifest": "models", "remove_unused": "models", "serialize_manifest": "models",
}


def __getattr__(name: str) -> object:
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(f".{module}", __name__), name)


def __dir__() -> list[str]:
    return sorted([*globals(), *_LAZY])


__all__ = [*contracts.__all__, *_LAZY]
