"""Offline model manifest, integrity verification, atomic activation, and structured readiness.

Standard library only: zero network calls, zero engine imports, zero local filesystem paths in errors or reprs.

On-disk layout under ``root``::

    root/store/<model_id>/<manifest_sha256>/   immutable verified model files + manifest.json
    root/active/<model_id>.json                atomic JSON pointer {"version": 1, "manifest": "<sha256>"}
    root/staging/<model_id>+<random>/          temporary staging directory (deleted on failure)
    root/locks/<model_id>.lock                 per-model non-blocking exclusive lock

Integrity scope: SHA-256 verification detects file damage, truncation, and partial writes assuming
only the host writes to ``root`` (an attacker with write access to ``root`` can alter the manifest
and active pointer as well).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import errno
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import stat
import sys
from typing import Literal
import unicodedata

if sys.platform == "win32":  # pragma: no cover - platform lock branch
    import ctypes
    import msvcrt
else:
    import fcntl

MANIFEST_VERSION = 1
POINTER_VERSION = 1
MAX_MANIFEST_BYTES = 1024 * 1024  # 1 MiB
MAX_MANIFEST_FILES = 4096
MAX_FILE_PATH_BYTES = 512
MAX_POINTER_BYTES = 4096
_COPY_CHUNK_BYTES = 65536
_WIN_LOCK_OFFSET = 0x7FFFFFF0
_SPACE_HEADROOM_BYTES = 65536

ModelState = Literal["ready", "missing", "corrupt", "incomplete", "incompatible"]
ModelErrorCode = Literal[
    "manifest-invalid",
    "source-incomplete",
    "source-corrupt",
    "incompatible",
    "no-space",
    "busy",
    "io-failed",
]
ModelCheckMode = Literal["none", "size", "sha256"]

_MODEL_ID_RE = re.compile(r"\A[a-z0-9][a-z0-9._-]{0,127}\Z")
_SHA256_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_WIN_RESERVED_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        "conin$",
        "conout$",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
        *(f"com{s}" for s in ("\u00b9", "\u00b2", "\u00b3")),
        *(f"lpt{s}" for s in ("\u00b9", "\u00b2", "\u00b3")),
    }
)
_WIN_UNSAFE_CHARS = frozenset('<>|?*"')
_NO_SPACE_ERRNOS = frozenset(
    code
    for code in (errno.ENOSPC, getattr(errno, "EDQUOT", None))
    if code is not None
)
_UNSUPPORTED_DIR_FSYNC_ERRNOS = frozenset(
    code
    for code in (
        errno.EINVAL,
        errno.EBADF,
        errno.EROFS,
        getattr(errno, "EOPNOTSUPP", None),
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "ENOSYS", None),
    )
    if code is not None
)


class ModelError(RuntimeError):
    """Structured offline model error. Never holds local filesystem paths."""

    code: ModelErrorCode
    detail: str
    hint: str

    def __init__(self, code: ModelErrorCode, detail: str, hint: str = "") -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.hint = hint

    def __repr__(self) -> str:
        return f"ModelError({self.code!r}, {self.detail!r})"

    def __reduce__(self) -> tuple[type, tuple[str, str, str]]:
        return type(self), (self.code, self.detail, self.hint)


@dataclass(frozen=True, repr=False)
class ModelFile:
    """One verified file entry inside a model manifest."""

    path: str
    size: int
    sha256: str

    def __repr__(self) -> str:
        return f"ModelFile(size={self.size}, sha256={self.sha256[:12]})"


@dataclass(frozen=True)
class ModelRequirements:
    """Runtime compatibility requirements declared by a model manifest."""

    platforms: tuple[str, ...] = ()
    memory_mb: int | None = None


@dataclass(frozen=True, repr=False)
class ModelManifest:
    """Parsed and validated model manifest (schema v1)."""

    version: int
    id: str
    revision: str
    engine: str
    format: str
    license: str = ""
    files: tuple[ModelFile, ...] = ()
    requires: ModelRequirements = ModelRequirements()
    source_url: str | None = None
    languages: tuple[str, ...] = ()

    @property
    def total_bytes(self) -> int:
        return sum(item.size for item in self.files)

    @property
    def min_memory_mb(self) -> int | None:
        return self.requires.memory_mb

    def __repr__(self) -> str:
        return (
            f"ModelManifest(id={self.id!r}, revision={self.revision!r}, "
            f"engine={self.engine!r}, files={len(self.files)}, total_bytes={self.total_bytes})"
        )


@dataclass(frozen=True, repr=False)
class ModelReadiness:
    """Structured readiness report produced without loading weights or touching the network."""

    state: ModelState
    model_id: str
    revision: str | None
    engine: str | None
    license: str | None
    total_bytes: int | None
    min_memory_mb: int | None
    hash_verified: bool
    checked: ModelCheckMode
    mismatched_count: int
    detail: str
    hint: str

    def to_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "model_id": self.model_id,
            "revision": self.revision,
            "engine": self.engine,
            "license": self.license,
            "total_bytes": self.total_bytes,
            "min_memory_mb": self.min_memory_mb,
            "hash_verified": self.hash_verified,
            "checked": self.checked,
            "mismatched_count": self.mismatched_count,
            "detail": self.detail,
            "hint": self.hint,
        }

    def __repr__(self) -> str:
        return (
            f"ModelReadiness(state={self.state!r}, model_id={self.model_id!r}, "
            f"revision={self.revision!r}, checked={self.checked!r}, "
            f"hash_verified={self.hash_verified!r}, mismatched={self.mismatched_count})"
        )


def _reject_non_json_constant(token: str) -> None:
    raise ValueError(f"Non-standard JSON constant: {token}")


_JSON_DECODE = json.JSONDecoder(parse_constant=_reject_non_json_constant).decode


def _errno_label(error: OSError) -> str:
    if error.errno is not None:
        return errno.errorcode.get(error.errno, f"errno-{error.errno}")
    return type(error).__name__


def _os_error_to_model_error(error: OSError, context: str) -> ModelError:
    if error.errno in _NO_SPACE_ERRNOS:
        return ModelError(
            "no-space",
            f"insufficient disk space during {context}",
            hint="Free disk space and retry.",
        )
    return ModelError(
        "io-failed",
        f"filesystem error during {context} ({_errno_label(error)})",
        hint="Check storage permissions and disk health, then retry.",
    )


def _has_control_or_surrogate(text: str) -> bool:
    for ch in text:
        code = ord(ch)
        if code < 0x20 or code == 0x7F or (0x80 <= code <= 0x9F) or (0xD800 <= code <= 0xDFFF):
            return True
    return False


def _validate_short_text(value: object, field: str, *, allow_empty: bool = False, max_bytes: int = 128) -> str:
    if type(value) is not str:
        raise ModelError("manifest-invalid", f"field {field} must be a string")
    if not allow_empty and not value:
        raise ModelError("manifest-invalid", f"field {field} must not be empty")
    if _has_control_or_surrogate(value):
        raise ModelError("manifest-invalid", f"field {field} contains invalid control characters")
    if len(value.encode("utf-8")) > max_bytes:
        raise ModelError("manifest-invalid", f"field {field} exceeds byte limit")
    return value


def _validate_model_id(value: object) -> str:
    if type(value) is not str or not _MODEL_ID_RE.match(value):
        raise ModelError("manifest-invalid", "invalid model id format")
    if value.endswith("."):
        raise ModelError("manifest-invalid", "model id must not end with a dot")
    stem = value.split(".", 1)[0].lower()
    if stem in _WIN_RESERVED_NAMES:
        raise ModelError("manifest-invalid", "model id uses a reserved device name")
    return value


def _validate_rel_path(value: object) -> str:
    if type(value) is not str or not value:
        raise ModelError("manifest-invalid", "file path must be a non-empty string")
    if _has_control_or_surrogate(value):
        raise ModelError("manifest-invalid", "file path contains control characters")
    if len(value.encode("utf-8")) > MAX_FILE_PATH_BYTES:
        raise ModelError("manifest-invalid", "file path exceeds 512 UTF-8 bytes")
    if value.startswith("/") or value.endswith("/"):
        raise ModelError("manifest-invalid", "file path must be relative without leading or trailing slash")
    if "\\" in value or ":" in value or any(ch in _WIN_UNSAFE_CHARS for ch in value):
        raise ModelError("manifest-invalid", "file path contains forbidden path characters")
    segments = value.split("/")
    for seg in segments:
        if not seg or seg in (".", ".."):
            raise ModelError("manifest-invalid", "file path contains empty or traversal segment")
        if seg.endswith(".") or seg.endswith(" "):
            raise ModelError("manifest-invalid", "file path segment must not end with a dot or space")
        stem = seg.split(".", 1)[0].rstrip(" .").lower()
        if stem in _WIN_RESERVED_NAMES:
            raise ModelError("manifest-invalid", "file path contains a reserved device name")
    if unicodedata.normalize("NFC", segments[0]).casefold() == "manifest.json":
        raise ModelError("manifest-invalid", "manifest.json is reserved and cannot be listed in files")
    return value


def _validate_files(files: Iterable[ModelFile]) -> tuple[ModelFile, ...]:
    items: list[ModelFile] = []
    seen_files: set[tuple[str, ...]] = set()
    seen_dirs: set[tuple[str, ...]] = set()

    for entry in files:
        if not isinstance(entry, ModelFile):
            raise ModelError("manifest-invalid", "files entry must be a ModelFile")
        if len(items) >= MAX_MANIFEST_FILES:
            raise ModelError("manifest-invalid", f"manifest exceeds maximum of {MAX_MANIFEST_FILES} files")
        path = _validate_rel_path(entry.path)
        if type(entry.size) is not int or entry.size < 0:
            raise ModelError("manifest-invalid", "file size must be a non-negative integer")
        if type(entry.sha256) is not str or not _SHA256_RE.match(entry.sha256):
            raise ModelError("manifest-invalid", "file sha256 must be 64 lowercase hex digits")
        norm_segs = tuple(unicodedata.normalize("NFC", seg).casefold() for seg in path.split("/"))
        if norm_segs in seen_files:
            raise ModelError("manifest-invalid", "duplicate or colliding file paths in manifest")
        seen_files.add(norm_segs)
        for depth in range(1, len(norm_segs)):
            seen_dirs.add(norm_segs[:depth])
        items.append(ModelFile(path=path, size=entry.size, sha256=entry.sha256))

    if not items:
        raise ModelError("manifest-invalid", "manifest must list at least one file")
    if seen_files & seen_dirs:
        raise ModelError("manifest-invalid", "file path collides with directory prefix in manifest")

    items.sort(key=lambda item: item.path)
    return tuple(items)


def _validate_requirements(requires: ModelRequirements) -> ModelRequirements:
    if not isinstance(requires, ModelRequirements):
        raise ModelError("manifest-invalid", "requires must be a ModelRequirements instance")
    if not isinstance(requires.platforms, tuple):
        raise ModelError("manifest-invalid", "requires.platforms must be a tuple")
    if len(requires.platforms) > 64:
        raise ModelError("manifest-invalid", "requires.platforms exceeds limit")
    clean_platforms = tuple(
        _validate_short_text(item, "requires.platforms", max_bytes=64)
        for item in requires.platforms
    )
    mem = requires.memory_mb
    if mem is not None and (type(mem) is not int or mem < 0):
        raise ModelError("manifest-invalid", "memory_mb must be a non-negative integer or None")
    return ModelRequirements(platforms=clean_platforms, memory_mb=mem)


def _validate_manifest(manifest: ModelManifest) -> ModelManifest:
    if not isinstance(manifest, ModelManifest):
        raise ModelError("manifest-invalid", "expected a ModelManifest")
    if type(manifest.version) is not int:
        raise ModelError("manifest-invalid", "manifest version must be an integer")
    if manifest.version != MANIFEST_VERSION:
        raise ModelError(
            "incompatible",
            f"unsupported manifest version {manifest.version}",
            hint="Upgrade the runtime or use a manifest v1 package.",
        )
    model_id = _validate_model_id(manifest.id)
    revision = _validate_short_text(manifest.revision, "revision", max_bytes=128)
    engine = _validate_short_text(manifest.engine, "engine", max_bytes=128)
    fmt = _validate_short_text(manifest.format, "format", max_bytes=128)
    lic = _validate_short_text(manifest.license, "license", allow_empty=True, max_bytes=128)
    req = _validate_requirements(manifest.requires)
    src_url = (
        None
        if manifest.source_url is None
        else _validate_short_text(manifest.source_url, "source_url", max_bytes=512)
    )
    if not isinstance(manifest.languages, tuple) or len(manifest.languages) > 128:
        raise ModelError("manifest-invalid", "languages must be a tuple of at most 128 items")
    langs = tuple(_validate_short_text(lang, "languages", max_bytes=32) for lang in manifest.languages)
    files = _validate_files(manifest.files)
    return ModelManifest(
        version=MANIFEST_VERSION,
        id=model_id,
        revision=revision,
        engine=engine,
        format=fmt,
        license=lic,
        files=files,
        requires=req,
        source_url=src_url,
        languages=langs,
    )


def _normalize_platform(value: str) -> str:
    lowered = value.strip().lower()
    if "-" not in lowered:
        return lowered
    os_part, arch_part = lowered.split("-", 1)
    if os_part in ("win32", "win"):
        os_part = "windows"
    elif os_part.startswith("linux"):
        os_part = "linux"
    if arch_part in ("amd64", "x64"):
        arch_part = "x86_64"
    elif arch_part == "aarch64":
        arch_part = "arm64"
    return f"{os_part}-{arch_part}"


def current_platform() -> str:
    """Return normalized current platform identifier such as ``linux-x86_64`` or ``darwin-arm64``."""
    os_part = sys.platform.lower()
    if os_part.startswith("linux"):
        os_part = "linux"
    elif os_part == "win32":
        os_part = "windows"
    arch = platform.machine().lower() or "unknown"
    return _normalize_platform(f"{os_part}-{arch}")


def _system_memory_mb() -> int | None:
    if sys.platform == "win32":  # pragma: no cover - Windows memory query
        try:
            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = _MemoryStatusEx()
            status.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.ullTotalPhys // (1024 * 1024))
        except Exception:
            return None
        return None
    try:
        page_size = os.sysconf("SC_PAGE_SIZE")
        phys_pages = os.sysconf("SC_PHYS_PAGES")
        if page_size > 0 and phys_pages > 0:
            return int((page_size * phys_pages) // (1024 * 1024))
    except (AttributeError, ValueError, OSError):
        pass
    try:
        with open("/proc/meminfo", "r", encoding="ascii", errors="ignore") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        return int(parts[1]) // 1024
    except OSError:
        pass
    return None


def _check_compatibility(
    manifest: ModelManifest,
    *,
    available_memory_mb: int | None = None,
    platform_id: str | None = None,
    allowed_engines: Iterable[str] | None = None,
) -> tuple[str, str] | None:
    """Return ``(detail, hint)`` when incompatible, or ``None`` when compatible."""
    if allowed_engines is not None:
        allowed = frozenset(allowed_engines)
        if manifest.engine not in allowed:
            return (
                "engine-incompatible",
                "Select a model packaged for a supported local engine.",
            )
    if manifest.requires.platforms:
        target_plat = _normalize_platform(platform_id if platform_id is not None else current_platform())
        supported = {_normalize_platform(p) for p in manifest.requires.platforms}
        if target_plat not in supported:
            return (
                "platform-incompatible",
                "Select a model built for this operating system and architecture.",
            )
    if manifest.min_memory_mb is not None:
        avail = available_memory_mb if available_memory_mb is not None else _system_memory_mb()
        if avail is not None and avail < manifest.min_memory_mb:
            return (
                f"memory-insufficient required_mb={manifest.min_memory_mb} available_mb={avail}",
                "Select a smaller model that fits available memory.",
            )
    return None


def _extract_nonneg_int_alias(mapping: Mapping[str, object], keys: tuple[str, ...], field: str) -> int | None:
    found: int | None = None
    for key in keys:
        if key not in mapping or mapping[key] is None:
            continue
        val = mapping[key]
        if type(val) is not int or val < 0:
            raise ModelError("manifest-invalid", f"field {field} must be a non-negative integer")
        if found is not None and found != val:
            raise ModelError("manifest-invalid", f"conflicting values for {field}")
        found = val
    return found


def parse_manifest(data: bytes | str) -> ModelManifest:
    """Parse and validate a v1 model manifest from UTF-8 bytes or string."""
    if isinstance(data, (bytes, bytearray, memoryview)):
        raw_bytes = bytes(data)
        if len(raw_bytes) > MAX_MANIFEST_BYTES:
            raise ModelError("manifest-invalid", "manifest exceeds 1 MiB limit")
        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            raise ModelError("manifest-invalid", "manifest is not valid UTF-8") from None
    elif isinstance(data, str):
        if len(data) > MAX_MANIFEST_BYTES or len(data.encode("utf-8", errors="surrogatepass")) > MAX_MANIFEST_BYTES:
            raise ModelError("manifest-invalid", "manifest exceeds 1 MiB limit")
        text = data
    else:
        raise ModelError("manifest-invalid", "manifest must be bytes or str")

    try:
        obj = _JSON_DECODE(text)
    except (ValueError, RecursionError):
        raise ModelError("manifest-invalid", "manifest is not valid JSON") from None

    if type(obj) is not dict:
        raise ModelError("manifest-invalid", "manifest root must be a JSON object")

    version = obj.get("version")
    if type(version) is not int:
        raise ModelError("manifest-invalid", "manifest version must be an integer")
    if version != MANIFEST_VERSION:
        raise ModelError(
            "incompatible",
            f"unsupported manifest version {version}",
            hint="Upgrade the runtime or use a manifest v1 package.",
        )

    model_id = _validate_model_id(obj.get("id"))
    revision = _validate_short_text(obj.get("revision"), "revision", max_bytes=128)
    engine = _validate_short_text(obj.get("engine"), "engine", max_bytes=128)
    fmt = _validate_short_text(obj.get("format"), "format", max_bytes=128)
    raw_license = obj.get("license", "")
    lic = _validate_short_text(raw_license, "license", allow_empty=True, max_bytes=128)

    # source_url / sourceUrl optional metadata
    src_a = obj.get("source_url")
    src_b = obj.get("sourceUrl")
    if src_a is not None and src_b is not None and src_a != src_b:
        raise ModelError("manifest-invalid", "conflicting source_url values")
    raw_src = src_a if src_a is not None else src_b
    source_url = (
        None
        if raw_src is None
        else _validate_short_text(raw_src, "source_url", max_bytes=512)
    )

    # languages optional list
    raw_langs = obj.get("languages")
    if raw_langs is None:
        languages: tuple[str, ...] = ()
    elif isinstance(raw_langs, list):
        if len(raw_langs) > 128:
            raise ModelError("manifest-invalid", "languages exceeds limit")
        languages = tuple(_validate_short_text(item, "languages", max_bytes=32) for item in raw_langs)
    else:
        raise ModelError("manifest-invalid", "languages must be a list of strings")

    # requires & memory aliases
    raw_req = obj.get("requires")
    if raw_req is None:
        req_dict: dict[str, object] = {}
    elif type(raw_req) is dict:
        req_dict = raw_req
    else:
        raise ModelError("manifest-invalid", "requires must be a JSON object")

    raw_platforms = req_dict.get("platforms")
    if raw_platforms is None:
        platforms: tuple[str, ...] = ()
    elif isinstance(raw_platforms, list):
        if len(raw_platforms) > 64:
            raise ModelError("manifest-invalid", "requires.platforms exceeds limit")
        platforms = tuple(
            _validate_short_text(item, "requires.platforms", max_bytes=64)
            for item in raw_platforms
        )
    else:
        raise ModelError("manifest-invalid", "requires.platforms must be a list of strings")

    top_mem = _extract_nonneg_int_alias(obj, ("min_memory_mb", "minMemoryMb"), "min_memory_mb")
    req_mem = _extract_nonneg_int_alias(req_dict, ("memoryMb", "memory_mb"), "requires.memoryMb")
    if top_mem is not None and req_mem is not None and top_mem != req_mem:
        raise ModelError("manifest-invalid", "conflicting min_memory_mb and requires.memoryMb values")
    memory_mb = req_mem if req_mem is not None else top_mem

    raw_files = obj.get("files")
    if not isinstance(raw_files, list):
        raise ModelError("manifest-invalid", "files must be a list")
    if len(raw_files) > MAX_MANIFEST_FILES:
        raise ModelError("manifest-invalid", f"manifest exceeds maximum of {MAX_MANIFEST_FILES} files")

    parsed_files: list[ModelFile] = []
    for item in raw_files:
        if type(item) is not dict:
            raise ModelError("manifest-invalid", "file entry must be a JSON object")
        path = _validate_rel_path(item.get("path"))
        size = _extract_nonneg_int_alias(item, ("size", "size_bytes", "sizeBytes"), "files[].size")
        if size is None:
            raise ModelError("manifest-invalid", "file entry is missing size")
        sha = item.get("sha256")
        if type(sha) is not str or not _SHA256_RE.match(sha):
            raise ModelError("manifest-invalid", "file sha256 must be 64 lowercase hex digits")
        parsed_files.append(ModelFile(path=path, size=size, sha256=sha))

    validated_files = _validate_files(parsed_files)
    return ModelManifest(
        version=MANIFEST_VERSION,
        id=model_id,
        revision=revision,
        engine=engine,
        format=fmt,
        license=lic,
        files=validated_files,
        requires=ModelRequirements(platforms=platforms, memory_mb=memory_mb),
        source_url=source_url,
        languages=languages,
    )


def serialize_manifest(manifest: ModelManifest) -> str:
    """Serialize a validated v1 manifest into canonical deterministic JSON."""
    clean = _validate_manifest(manifest)
    payload: dict[str, object] = {
        "version": clean.version,
        "id": clean.id,
        "revision": clean.revision,
        "engine": clean.engine,
        "format": clean.format,
        "license": clean.license,
        "files": [
            {"path": item.path, "size": item.size, "sha256": item.sha256}
            for item in clean.files
        ],
    }
    requires_obj: dict[str, object] = {}
    if clean.requires.platforms:
        requires_obj["platforms"] = list(clean.requires.platforms)
    if clean.requires.memory_mb is not None:
        requires_obj["memoryMb"] = clean.requires.memory_mb
    if requires_obj:
        payload["requires"] = requires_obj
    if clean.source_url is not None:
        payload["source_url"] = clean.source_url
    if clean.languages:
        payload["languages"] = list(clean.languages)

    encoded = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False
    )
    if len(encoded.encode("utf-8")) > MAX_MANIFEST_BYTES:
        raise ModelError("manifest-invalid", "serialized manifest exceeds 1 MiB limit")
    return encoded


def manifest_digest(manifest: ModelManifest) -> str:
    """Return the canonical SHA-256 hex digest of ``serialize_manifest(manifest)``."""
    return hashlib.sha256(serialize_manifest(manifest).encode("utf-8")).hexdigest()


def _hash_open_fd(fd: int) -> tuple[int, str]:
    hasher = hashlib.sha256()
    total = 0
    while True:
        chunk = os.read(fd, _COPY_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        hasher.update(chunk)
    return total, hasher.hexdigest()


def create_manifest(
    folder: str | Path,
    *,
    id: str,
    revision: str,
    engine: str,
    format: str,
    license: str = "",
    requires: ModelRequirements | Mapping[str, object] | None = None,
    min_memory_mb: int | None = None,
    source_url: str | None = None,
    languages: Iterable[str] = (),
) -> ModelManifest:
    """Scan a local model folder and build a verified v1 ``ModelManifest``.

    Symlinks inside ``folder`` are followed (supporting cache layouts) and must resolve to regular files.
    """
    model_id = _validate_model_id(id)
    rev = _validate_short_text(revision, "revision", max_bytes=128)
    eng = _validate_short_text(engine, "engine", max_bytes=128)
    fmt = _validate_short_text(format, "format", max_bytes=128)
    lic = _validate_short_text(license, "license", allow_empty=True, max_bytes=128)

    if requires is None:
        req_platforms: tuple[str, ...] = ()
        req_mem: int | None = None
    elif isinstance(requires, ModelRequirements):
        req_platforms = requires.platforms
        req_mem = requires.memory_mb
    elif isinstance(requires, Mapping):
        raw_p = requires.get("platforms")
        if raw_p is None:
            req_platforms = ()
        elif isinstance(raw_p, (list, tuple)):
            req_platforms = tuple(str(x) if type(x) is str else x for x in raw_p)  # type: ignore[misc]
        else:
            raise ModelError("manifest-invalid", "requires.platforms must be a sequence of strings")
        req_mem = _extract_nonneg_int_alias(requires, ("memoryMb", "memory_mb"), "requires.memoryMb")
    else:
        raise ModelError("manifest-invalid", "requires must be ModelRequirements, mapping, or None")

    if min_memory_mb is not None:
        if type(min_memory_mb) is not int or min_memory_mb < 0:
            raise ModelError("manifest-invalid", "min_memory_mb must be a non-negative integer")
        if req_mem is not None and req_mem != min_memory_mb:
            raise ModelError("manifest-invalid", "conflicting min_memory_mb and requires.memory_mb")
        req_mem = min_memory_mb

    clean_req = _validate_requirements(ModelRequirements(platforms=req_platforms, memory_mb=req_mem))
    clean_langs = tuple(languages)

    root_path = Path(folder)
    try:
        st_root = os.stat(root_path)
    except FileNotFoundError:
        raise ModelError("source-incomplete", "source folder does not exist") from None
    except OSError as error:
        raise _os_error_to_model_error(error, "create-manifest") from None
    if not stat.S_ISDIR(st_root.st_mode):
        raise ModelError("source-incomplete", "source folder is not a directory")

    entries: list[ModelFile] = []
    visited_dirs: set[tuple[int, int]] = set()
    root_key = (st_root.st_dev, st_root.st_ino)
    if root_key != (0, 0):
        visited_dirs.add(root_key)

    def _walk(current: Path, rel_prefix: str) -> None:
        try:
            children = sorted(os.scandir(current), key=lambda e: e.name)
        except OSError as error:
            raise _os_error_to_model_error(error, "create-manifest") from None
        for entry in children:
            rel_path = f"{rel_prefix}/{entry.name}" if rel_prefix else entry.name
            try:
                st = os.stat(entry.path)
            except FileNotFoundError:
                raise ModelError("source-incomplete", "broken symlink or missing source file") from None
            except OSError as error:
                raise _os_error_to_model_error(error, "create-manifest") from None

            if stat.S_ISDIR(st.st_mode):
                dir_key = (st.st_dev, st.st_ino)
                if dir_key != (0, 0):
                    if dir_key in visited_dirs:
                        raise ModelError("source-corrupt", "directory symlink cycle detected in source")
                    visited_dirs.add(dir_key)
                try:
                    _walk(Path(entry.path), rel_path)
                finally:
                    if dir_key != (0, 0):
                        visited_dirs.discard(dir_key)
            elif stat.S_ISREG(st.st_mode):
                if len(entries) >= MAX_MANIFEST_FILES:
                    raise ModelError("manifest-invalid", f"source exceeds maximum of {MAX_MANIFEST_FILES} files")
                valid_rel = _validate_rel_path(rel_path)
                try:
                    fd = os.open(
                        entry.path,
                        os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0),
                    )
                except FileNotFoundError:
                    raise ModelError("source-incomplete", "source file disappeared while scanning") from None
                except OSError as error:
                    raise _os_error_to_model_error(error, "create-manifest") from None
                try:
                    fst = os.fstat(fd)
                    if not stat.S_ISREG(fst.st_mode):
                        raise ModelError("source-corrupt", "source entry is not a regular file")
                    size, digest = _hash_open_fd(fd)
                except OSError as error:
                    raise _os_error_to_model_error(error, "create-manifest") from None
                finally:
                    os.close(fd)
                entries.append(ModelFile(path=valid_rel, size=size, sha256=digest))
            else:
                raise ModelError("source-corrupt", "source contains a non-regular filesystem entry")

    _walk(root_path, "")
    manifest = ModelManifest(
        version=MANIFEST_VERSION,
        id=model_id,
        revision=rev,
        engine=eng,
        format=fmt,
        license=lic,
        files=_validate_files(entries),
        requires=clean_req,
        source_url=source_url,
        languages=clean_langs,
    )
    # Validate full manifest including serialized size limit
    clean = _validate_manifest(manifest)
    serialize_manifest(clean)
    return clean


def _ensure_private_dir(directory: Path) -> None:
    os.makedirs(directory, mode=0o700, exist_ok=True)


def _fsync_dir(directory: Path, *, required: bool = True, context: str = "dir-fsync") -> None:
    if sys.platform == "win32":
        return
    dfd: int | None = None
    try:
        dfd = os.open(str(directory), os.O_RDONLY)
        os.fsync(dfd)
    except OSError as error:
        if error.errno in _UNSUPPORTED_DIR_FSYNC_ERRNOS or not required:
            return
        raise _os_error_to_model_error(error, context) from None
    finally:
        if dfd is not None:
            os.close(dfd)


def _lock_fd(fd: int) -> None:
    if sys.platform == "win32":  # pragma: no cover - Windows locking
        pos = os.lseek(fd, 0, os.SEEK_CUR)
        os.lseek(fd, _WIN_LOCK_OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            raise ModelError(
                "busy",
                "model lock is held by another operation",
                hint="Wait for the other operation to finish and retry.",
            ) from None
        finally:
            os.lseek(fd, pos, os.SEEK_SET)
    else:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                raise ModelError(
                    "busy",
                    "model lock is held by another operation",
                    hint="Wait for the other operation to finish and retry.",
                ) from None
            raise _os_error_to_model_error(error, "lock") from None


def _unlock_fd(fd: int) -> None:
    if sys.platform == "win32":  # pragma: no cover - Windows locking
        try:
            pos = os.lseek(fd, 0, os.SEEK_CUR)
            os.lseek(fd, _WIN_LOCK_OFFSET, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            finally:
                os.lseek(fd, pos, os.SEEK_SET)
        except OSError:
            pass
    else:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass


def _same_file(fd: int, path: Path) -> bool:
    if sys.platform == "win32":
        return True
    st_fd = os.fstat(fd)
    try:
        st_path = os.stat(path)
    except FileNotFoundError:
        return False
    return st_fd.st_dev == st_path.st_dev and st_fd.st_ino == st_path.st_ino


class _ModelLock:
    """Per-model non-blocking exclusive file lock."""

    def __init__(self, root: Path, model_id: str) -> None:
        self._locks_dir = root / "locks"
        self._path = self._locks_dir / f"{model_id}.lock"
        self._fd: int | None = None

    def __enter__(self) -> _ModelLock:
        try:
            _ensure_private_dir(self._locks_dir)
        except OSError as error:
            raise _os_error_to_model_error(error, "lock") from None

        fd = -1
        for _ in range(64):
            try:
                fd = os.open(
                    str(self._path),
                    os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0),
                    0o600,
                )
            except OSError as error:
                raise _os_error_to_model_error(error, "lock") from None
            try:
                _lock_fd(fd)
                if _same_file(fd, self._path):
                    break
                _unlock_fd(fd)
                os.close(fd)
                fd = -1
            except BaseException:
                os.close(fd)
                raise
        if fd == -1:
            raise ModelError("busy", "model lock rotated repeatedly", hint="Retry the operation.")
        self._fd = fd
        return self

    def __exit__(self, *_: object) -> None:
        fd = self._fd
        if fd is not None:
            self._fd = None
            try:
                _unlock_fd(fd)
            finally:
                os.close(fd)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    written = 0
    total = len(view)
    while written < total:
        n = os.write(fd, view[written:])
        if n <= 0:
            raise OSError(errno.ENOSPC, "short write")
        written += n


def _is_symlink_path(path: Path) -> bool:
    try:
        return stat.S_ISLNK(os.lstat(path).st_mode)
    except OSError:
        return False


def _open_store_file_nofollow(store_dir: Path, rel_path: str) -> int:
    """Open a file inside ``store_dir`` refusing symlinks on every path component."""
    current = store_dir
    parts = rel_path.split("/")
    for seg in parts[:-1]:
        current = current / seg
        st = os.lstat(current)
        if stat.S_ISLNK(st.st_mode):
            raise OSError(errno.ELOOP, "symlink in store")
        if not stat.S_ISDIR(st.st_mode):
            raise OSError(errno.ENOTDIR, "not a directory")
    leaf = current / parts[-1]
    st_leaf = os.lstat(leaf)
    if stat.S_ISLNK(st_leaf.st_mode):
        raise OSError(errno.ELOOP, "symlink in store")
    if not stat.S_ISREG(st_leaf.st_mode):
        raise OSError(errno.EISDIR if stat.S_ISDIR(st_leaf.st_mode) else errno.EINVAL, "not a regular file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    return os.open(str(leaf), flags)


def _read_regular_file_nofollow(path: Path, max_bytes: int) -> bytes:
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        raise OSError(errno.ELOOP, "symlink not allowed")
    if not stat.S_ISREG(st.st_mode):
        raise OSError(errno.EINVAL, "not a regular file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(str(path), flags)
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise OSError(errno.EINVAL, "not a regular file")
        if fst.st_size > max_bytes:
            raise ValueError("file exceeds maximum allowed size")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(_COPY_CHUNK_BYTES, max_bytes - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("file exceeds maximum allowed size")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _read_active_pointer(root: Path, model_id: str) -> tuple[str | None, str | None, str]:
    """Read ``active/<model_id>.json``.

    Returns ``(state_override, manifest_sha, detail)``:
    - ``("missing", None, "no-active-model")`` when absent
    - ``("incompatible", None, "pointer-version-unsupported")`` when pointer version != 1
    - ``("corrupt", None, "pointer-corrupt")`` when unreadable/malformed/symlinked
    - ``(None, sha256, "ok")`` when valid
    """
    pointer_path = root / "active" / f"{model_id}.json"
    try:
        raw = _read_regular_file_nofollow(pointer_path, MAX_POINTER_BYTES)
    except (FileNotFoundError, NotADirectoryError):
        return ("missing", None, "no-active-model")
    except (OSError, ValueError):
        return ("corrupt", None, "pointer-corrupt")

    try:
        obj = _JSON_DECODE(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return ("corrupt", None, "pointer-corrupt")

    if type(obj) is not dict:
        return ("corrupt", None, "pointer-corrupt")
    version = obj.get("version")
    if type(version) is not int:
        return ("corrupt", None, "pointer-corrupt")
    if version != POINTER_VERSION:
        return ("incompatible", None, "pointer-version-unsupported")
    manifest_sha = obj.get("manifest")
    if type(manifest_sha) is not str or not _SHA256_RE.match(manifest_sha):
        return ("corrupt", None, "pointer-corrupt")
    return (None, manifest_sha, "ok")


def _count_unlisted_store_entries(store_dir: Path, expected_paths: frozenset[str]) -> int:
    """Count unlisted files, symlinks, or non-regular entries inside ``store_dir``.

    Skips root ``manifest.json`` and exact ``.DS_Store`` metadata files. Other dotfiles
    (such as ``._model.safetensors``) are flagged because wildcard globs match them.
    """
    expected_dirs: set[str] = set()
    for p in expected_paths:
        parts = p.split("/")
        for depth in range(1, len(parts)):
            expected_dirs.add("/".join(parts[:depth]))
    known_paths = expected_paths | expected_dirs
    extra = 0

    def _scan(current: Path, rel_prefix: str) -> None:
        nonlocal extra
        try:
            entries = list(os.scandir(current))
        except OSError:
            extra += 1
            return
        for entry in entries:
            name = entry.name
            if name == ".DS_Store":
                continue
            rel = f"{rel_prefix}/{name}" if rel_prefix else name
            if not rel_prefix and name == "manifest.json":
                continue
            try:
                st = os.lstat(entry.path)
            except OSError:
                extra += 1
                continue
            if stat.S_ISLNK(st.st_mode):
                # Symlinks on manifest files/parent dirs are already counted by _verify_store_files.
                if rel not in known_paths:
                    extra += 1
            elif stat.S_ISDIR(st.st_mode):
                _scan(Path(entry.path), rel)
            elif stat.S_ISREG(st.st_mode):
                if rel not in expected_paths:
                    extra += 1
            else:
                if rel not in known_paths:
                    extra += 1

    _scan(store_dir, "")
    return extra


def _verify_store_files(
    store_dir: Path,
    manifest: ModelManifest,
    *,
    deep: bool,
    raise_io_errors: bool = False,
) -> tuple[int, int, int, int, int]:
    """Return ``(missing, truncated, oversized, hash_mismatch, invalid_or_io)``."""
    missing = 0
    truncated = 0
    oversized = 0
    hash_mismatch = 0
    invalid = 0

    for mf in manifest.files:
        try:
            fd = _open_store_file_nofollow(store_dir, mf.path)
        except (FileNotFoundError, NotADirectoryError):
            missing += 1
            continue
        except OSError as error:
            if raise_io_errors and error.errno not in (errno.ELOOP, errno.EISDIR, errno.EINVAL):
                raise _os_error_to_model_error(error, "store-verify") from None
            invalid += 1
            continue

        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                invalid += 1
                continue
            if st.st_size < mf.size:
                truncated += 1
                continue
            if st.st_size > mf.size:
                oversized += 1
                continue
            if deep:
                read_bytes, digest = _hash_open_fd(fd)
                if read_bytes < mf.size:
                    truncated += 1
                elif read_bytes > mf.size:
                    oversized += 1
                elif digest != mf.sha256:
                    hash_mismatch += 1
        except OSError as error:
            if raise_io_errors:
                raise _os_error_to_model_error(error, "store-verify") from None
            invalid += 1
        finally:
            os.close(fd)

    if deep:
        expected_paths = frozenset(mf.path for mf in manifest.files)
        invalid += _count_unlisted_store_entries(store_dir, expected_paths)

    return missing, truncated, oversized, hash_mismatch, invalid


def _verify_store_dir_exact(store_dir: Path, manifest: ModelManifest, expected_manifest_sha: str) -> bool:
    """Return True iff ``store_dir`` holds the exact manifest hash and all verified files.

    Raises ``ModelError('io-failed', ...)`` on transient OS read errors instead of treating a
    readable store as corrupt.
    """
    try:
        st_dir = os.lstat(store_dir)
    except FileNotFoundError:
        return False
    except OSError as error:
        raise _os_error_to_model_error(error, "store-verify") from None
    if not stat.S_ISDIR(st_dir.st_mode) or stat.S_ISLNK(st_dir.st_mode):
        return False
    try:
        raw_manifest = _read_regular_file_nofollow(store_dir / "manifest.json", MAX_MANIFEST_BYTES)
    except FileNotFoundError:
        return False
    except ValueError:
        return False
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.EINVAL, errno.EISDIR, errno.ENOTDIR):
            return False
        raise _os_error_to_model_error(error, "store-verify") from None
    if hashlib.sha256(raw_manifest).hexdigest() != expected_manifest_sha:
        return False
    counts = _verify_store_files(store_dir, manifest, deep=True, raise_io_errors=True)
    return sum(counts) == 0


def _evaluate_readiness(
    root: str | Path,
    model_id: str,
    *,
    deep: bool = False,
    available_memory_mb: int | None = None,
    platform_id: str | None = None,
    allowed_engines: Iterable[str] | None = None,
) -> tuple[ModelReadiness, Path | None]:
    clean_id = _validate_model_id(model_id)
    if type(deep) is not bool:
        raise ValueError("deep must be a bool")
    if available_memory_mb is not None and (type(available_memory_mb) is not int or available_memory_mb < 0):
        raise ValueError("available_memory_mb must be a non-negative integer or None")
    if platform_id is not None and (type(platform_id) is not str or not platform_id.strip()):
        raise ValueError("platform_id must be a non-empty string or None")

    root_path = Path(root)
    ptr_state, pointer_sha, ptr_detail = _read_active_pointer(root_path, clean_id)
    if ptr_state == "missing":
        return (
            ModelReadiness(
                state="missing",
                model_id=clean_id,
                revision=None,
                engine=None,
                license=None,
                total_bytes=None,
                min_memory_mb=None,
                hash_verified=False,
                checked="none",
                mismatched_count=0,
                detail=ptr_detail,
                hint="Download the model files and call activate_model() before starting a session.",
            ),
            None,
        )
    if ptr_state == "incompatible":
        return (
            ModelReadiness(
                state="incompatible",
                model_id=clean_id,
                revision=None,
                engine=None,
                license=None,
                total_bytes=None,
                min_memory_mb=None,
                hash_verified=False,
                checked="none",
                mismatched_count=0,
                detail=ptr_detail,
                hint="Upgrade the runtime to read this active model pointer.",
            ),
            None,
        )
    if ptr_state == "corrupt" or pointer_sha is None:
        return (
            ModelReadiness(
                state="corrupt",
                model_id=clean_id,
                revision=None,
                engine=None,
                license=None,
                total_bytes=None,
                min_memory_mb=None,
                hash_verified=False,
                checked="none",
                mismatched_count=1,
                detail=ptr_detail,
                hint="Re-activate the model from a verified source.",
            ),
            None,
        )

    store_dir = root_path / "store" / clean_id / pointer_sha
    try:
        st_store = os.lstat(store_dir)
        if not stat.S_ISDIR(st_store.st_mode) or stat.S_ISLNK(st_store.st_mode):
            raise OSError(errno.ENOTDIR, "invalid store directory")
        raw_manifest = _read_regular_file_nofollow(store_dir / "manifest.json", MAX_MANIFEST_BYTES)
    except (OSError, ValueError):
        return (
            ModelReadiness(
                state="corrupt",
                model_id=clean_id,
                revision=None,
                engine=None,
                license=None,
                total_bytes=None,
                min_memory_mb=None,
                hash_verified=False,
                checked="none",
                mismatched_count=1,
                detail="manifest-unreadable",
                hint="Re-activate the model from a verified source.",
            ),
            None,
        )

    if hashlib.sha256(raw_manifest).hexdigest() != pointer_sha:
        return (
            ModelReadiness(
                state="corrupt",
                model_id=clean_id,
                revision=None,
                engine=None,
                license=None,
                total_bytes=None,
                min_memory_mb=None,
                hash_verified=False,
                checked="none",
                mismatched_count=1,
                detail="manifest-hash-mismatch",
                hint="Re-activate the model from a verified source.",
            ),
            None,
        )

    try:
        manifest = parse_manifest(raw_manifest)
    except ModelError as error:
        if error.code == "incompatible":
            return (
                ModelReadiness(
                    state="incompatible",
                    model_id=clean_id,
                    revision=None,
                    engine=None,
                    license=None,
                    total_bytes=None,
                    min_memory_mb=None,
                    hash_verified=False,
                    checked="none",
                    mismatched_count=0,
                    detail=error.detail,
                    hint=error.hint or "Upgrade the runtime or install a compatible model manifest.",
                ),
                None,
            )
        return (
            ModelReadiness(
                state="corrupt",
                model_id=clean_id,
                revision=None,
                engine=None,
                license=None,
                total_bytes=None,
                min_memory_mb=None,
                hash_verified=False,
                checked="none",
                mismatched_count=1,
                detail="manifest-invalid",
                hint="Re-activate the model from a verified source.",
            ),
            None,
        )

    if manifest.id != clean_id:
        return (
            ModelReadiness(
                state="corrupt",
                model_id=clean_id,
                revision=manifest.revision,
                engine=manifest.engine,
                license=manifest.license,
                total_bytes=manifest.total_bytes,
                min_memory_mb=manifest.min_memory_mb,
                hash_verified=False,
                checked="none",
                mismatched_count=1,
                detail="manifest-id-mismatch",
                hint="Re-activate the model from a verified source.",
            ),
            None,
        )

    incompat = _check_compatibility(
        manifest,
        available_memory_mb=available_memory_mb,
        platform_id=platform_id,
        allowed_engines=allowed_engines,
    )
    if incompat is not None:
        detail, hint = incompat
        return (
            ModelReadiness(
                state="incompatible",
                model_id=clean_id,
                revision=manifest.revision,
                engine=manifest.engine,
                license=manifest.license,
                total_bytes=manifest.total_bytes,
                min_memory_mb=manifest.min_memory_mb,
                hash_verified=False,
                checked="none",
                mismatched_count=0,
                detail=detail,
                hint=hint,
            ),
            None,
        )

    missing, truncated, oversized, hash_mismatch, invalid = _verify_store_files(
        store_dir, manifest, deep=deep
    )
    checked: ModelCheckMode = "sha256" if deep else "size"
    incomplete_count = missing + truncated
    corrupt_count = oversized + hash_mismatch + invalid
    total_mismatched = incomplete_count + corrupt_count

    if incomplete_count > 0:
        return (
            ModelReadiness(
                state="incomplete",
                model_id=clean_id,
                revision=manifest.revision,
                engine=manifest.engine,
                license=manifest.license,
                total_bytes=manifest.total_bytes,
                min_memory_mb=manifest.min_memory_mb,
                hash_verified=False,
                checked=checked,
                mismatched_count=total_mismatched,
                detail=f"files-incomplete missing={missing} truncated={truncated}",
                hint="Re-download the missing or truncated files and re-activate the model.",
            ),
            None,
        )

    if corrupt_count > 0:
        return (
            ModelReadiness(
                state="corrupt",
                model_id=clean_id,
                revision=manifest.revision,
                engine=manifest.engine,
                license=manifest.license,
                total_bytes=manifest.total_bytes,
                min_memory_mb=manifest.min_memory_mb,
                hash_verified=False,
                checked=checked,
                mismatched_count=total_mismatched,
                detail=(
                    f"files-corrupt oversized={oversized} "
                    f"hash_mismatch={hash_mismatch} invalid={invalid}"
                ),
                hint="Re-activate the model from a verified source.",
            ),
            None,
        )

    return (
        ModelReadiness(
            state="ready",
            model_id=clean_id,
            revision=manifest.revision,
            engine=manifest.engine,
            license=manifest.license,
            total_bytes=manifest.total_bytes,
            min_memory_mb=manifest.min_memory_mb,
            hash_verified=deep,
            checked=checked,
            mismatched_count=0,
            detail=f"ok files={len(manifest.files)}",
            hint="",
        ),
        store_dir,
    )


def model_readiness(
    root: str | Path,
    model_id: str,
    *,
    deep: bool = False,
    available_memory_mb: int | None = None,
    platform_id: str | None = None,
    allowed_engines: Iterable[str] | None = None,
) -> ModelReadiness:
    """Inspect active model readiness without loading weights, importing engines, or touching the network."""
    readiness, _ = _evaluate_readiness(
        root,
        model_id,
        deep=deep,
        available_memory_mb=available_memory_mb,
        platform_id=platform_id,
        allowed_engines=allowed_engines,
    )
    return readiness


def model_path(
    root: str | Path,
    model_id: str,
    *,
    deep: bool = False,
    available_memory_mb: int | None = None,
    platform_id: str | None = None,
    allowed_engines: Iterable[str] | None = None,
) -> Path:
    """Return the verified active store directory for ``model_id``, or raise ``ModelError``."""
    readiness, store_dir = _evaluate_readiness(
        root,
        model_id,
        deep=deep,
        available_memory_mb=available_memory_mb,
        platform_id=platform_id,
        allowed_engines=allowed_engines,
    )
    if readiness.state == "ready" and store_dir is not None:
        return store_dir
    if readiness.state in ("missing", "incomplete"):
        raise ModelError("source-incomplete", f"{readiness.state}: {readiness.detail}", hint=readiness.hint)
    if readiness.state == "incompatible":
        raise ModelError("incompatible", f"incompatible: {readiness.detail}", hint=readiness.hint)
    raise ModelError("source-corrupt", f"corrupt: {readiness.detail}", hint=readiness.hint)


def _clean_orphan_staging(root: Path, model_id: str) -> int:
    removed = 0
    staging_root = root / "staging"
    if staging_root.is_dir():
        prefix = f"{model_id}+"
        try:
            entries = list(staging_root.iterdir())
        except OSError:
            entries = []
        for entry in entries:
            if entry.name.startswith(prefix):
                try:
                    if entry.is_symlink() or entry.is_file():
                        entry.unlink()
                    else:
                        shutil.rmtree(entry)
                    removed += 1
                except OSError:
                    pass

    active_dir = root / "active"
    if active_dir.is_dir():
        tmp_prefix = f".{model_id}+"
        try:
            active_entries = list(active_dir.iterdir())
        except OSError:
            active_entries = []
        for entry in active_entries:
            if entry.name.startswith(tmp_prefix) and entry.name.endswith(".tmp"):
                try:
                    entry.unlink()
                except OSError:
                    pass
    return removed


def _copy_and_verify_file(
    source_root: Path,
    staging_dir: Path,
    mf: ModelFile,
    index: int,
    *,
    fsync: bool,
) -> None:
    src_path = source_root.joinpath(*mf.path.split("/"))
    try:
        src_fd = os.open(
            str(src_path),
            os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0),
        )
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        raise ModelError(
            "source-incomplete",
            f"missing source file (index {index})",
            hint="Re-download all files listed in the manifest and retry.",
        ) from None
    except OSError as error:
        if error.errno == errno.ENXIO:
            raise ModelError(
                "source-corrupt",
                f"source entry is not a regular file (index {index})",
                hint="Provide regular files matching the manifest and retry.",
            ) from None
        raise _os_error_to_model_error(error, "source-open") from None

    dst_path = staging_dir.joinpath(*mf.path.split("/"))
    dst_fd: int | None = None
    try:
        st = os.fstat(src_fd)
        if not stat.S_ISREG(st.st_mode):
            raise ModelError(
                "source-corrupt",
                f"source entry is not a regular file (index {index})",
                hint="Provide regular files matching the manifest and retry.",
            )
        if st.st_size < mf.size:
            raise ModelError(
                "source-incomplete",
                f"source file is truncated (index {index})",
                hint="Finish downloading the file and retry.",
            )
        if st.st_size > mf.size:
            raise ModelError(
                "source-corrupt",
                f"source file is larger than expected (index {index})",
                hint="Re-download the file from a trusted source and retry.",
            )

        try:
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            dst_fd = os.open(
                str(dst_path),
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                0o600,
            )
        except OSError as error:
            raise _os_error_to_model_error(error, "staging-create") from None

        copied = 0
        try:
            while True:
                chunk = os.read(src_fd, _COPY_CHUNK_BYTES)
                if not chunk:
                    break
                copied += len(chunk)
                if copied > mf.size:
                    raise ModelError(
                        "source-corrupt",
                        f"source file grew beyond expected size (index {index})",
                        hint="Re-download the file and retry.",
                    )
                _write_all(dst_fd, chunk)
            if copied < mf.size:
                raise ModelError(
                    "source-incomplete",
                    f"source file ended before expected size (index {index})",
                    hint="Finish downloading the file and retry.",
                )
            if fsync:
                os.fsync(dst_fd)
        except OSError as error:
            raise _os_error_to_model_error(error, "staging-write") from None
    finally:
        if dst_fd is not None:
            os.close(dst_fd)
        os.close(src_fd)

    # Re-read the staged copy from disk to verify exact byte size and SHA-256.
    try:
        vfd = _open_store_file_nofollow(staging_dir, mf.path)
    except OSError as error:
        raise _os_error_to_model_error(error, "staging-verify") from None
    try:
        verified_bytes, digest = _hash_open_fd(vfd)
    except OSError as error:
        raise _os_error_to_model_error(error, "staging-verify") from None
    finally:
        os.close(vfd)

    if verified_bytes < mf.size:
        raise ModelError(
            "source-incomplete",
            f"staged file is shorter than expected (index {index})",
            hint="Retry activation.",
        )
    if verified_bytes > mf.size:
        raise ModelError(
            "source-corrupt",
            f"staged file is longer than expected (index {index})",
            hint="Retry activation.",
        )
    if digest != mf.sha256:
        raise ModelError(
            "source-corrupt",
            f"sha256 mismatch (index {index})",
            hint="Re-download the file and retry activation.",
        )


def _write_pointer_atomic(root: Path, model_id: str, manifest_sha: str, *, fsync: bool) -> None:
    active_dir = root / "active"
    _ensure_private_dir(active_dir)
    pointer_bytes = json.dumps(
        {"version": POINTER_VERSION, "manifest": manifest_sha},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    tmp_ptr = active_dir / f".{model_id}+{secrets.token_hex(8)}.tmp"
    active_ptr = active_dir / f"{model_id}.json"

    fd: int | None = None
    try:
        fd = os.open(
            str(tmp_ptr),
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
            0o600,
        )
        _write_all(fd, pointer_bytes)
        if fsync:
            os.fsync(fd)
        os.close(fd)
        fd = None
        os.replace(tmp_ptr, active_ptr)
    except OSError as error:
        if fd is not None:
            os.close(fd)
        try:
            tmp_ptr.unlink()
        except OSError:
            pass
        raise _os_error_to_model_error(error, "pointer-update") from None
    except BaseException:
        if fd is not None:
            os.close(fd)
        try:
            tmp_ptr.unlink()
        except OSError:
            pass
        raise
    if fsync:
        _fsync_dir(active_dir, required=False, context="active-dir-fsync")


def activate_model(
    root: str | Path,
    source: str | Path,
    manifest: ModelManifest | bytes | str,
    *,
    available_memory_mb: int | None = None,
    platform_id: str | None = None,
    allowed_engines: Iterable[str] | None = None,
    fsync: bool = True,
) -> ModelReadiness:
    """Verify all files from ``source`` against ``manifest`` and atomically switch the active model.

    Any failure leaves the previously active model completely untouched.
    """
    if isinstance(manifest, (bytes, str)):
        parsed = parse_manifest(manifest)
    elif isinstance(manifest, ModelManifest):
        parsed = _validate_manifest(manifest)
    else:
        raise ModelError("manifest-invalid", "manifest must be a ModelManifest, bytes, or str")

    if available_memory_mb is not None and (type(available_memory_mb) is not int or available_memory_mb < 0):
        raise ValueError("available_memory_mb must be a non-negative integer or None")
    if platform_id is not None and (type(platform_id) is not str or not platform_id.strip()):
        raise ValueError("platform_id must be a non-empty string or None")

    incompat = _check_compatibility(
        parsed,
        available_memory_mb=available_memory_mb,
        platform_id=platform_id,
        allowed_engines=allowed_engines,
    )
    if incompat is not None:
        detail, hint = incompat
        raise ModelError("incompatible", detail, hint=hint)

    manifest_bytes = serialize_manifest(parsed).encode("utf-8")
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()

    source_path = Path(source)
    try:
        st_source = os.stat(source_path)
    except FileNotFoundError:
        raise ModelError(
            "source-incomplete",
            "source directory does not exist",
            hint="Download the model files before calling activate_model().",
        ) from None
    except OSError as error:
        raise _os_error_to_model_error(error, "source-stat") from None
    if not stat.S_ISDIR(st_source.st_mode):
        raise ModelError("source-incomplete", "source is not a directory")

    root_path = Path(root)
    try:
        _ensure_private_dir(root_path)
        store_model_dir = root_path / "store" / parsed.id
        staging_root = root_path / "staging"
        _ensure_private_dir(store_model_dir)
        _ensure_private_dir(staging_root)
        _ensure_private_dir(root_path / "active")
    except OSError as error:
        raise _os_error_to_model_error(error, "prepare-root") from None

    with _ModelLock(root_path, parsed.id):
        _clean_orphan_staging(root_path, parsed.id)
        target_store = store_model_dir / manifest_sha

        # Idempotent fast path: identical manifest already verified in store.
        if target_store.exists() and _verify_store_dir_exact(target_store, parsed, manifest_sha):
            if fsync:
                _fsync_dir(target_store, required=True, context="store-dir-fsync")
                _fsync_dir(store_model_dir, required=True, context="store-dir-fsync")
            _write_pointer_atomic(root_path, parsed.id, manifest_sha, fsync=fsync)
            return ModelReadiness(
                state="ready",
                model_id=parsed.id,
                revision=parsed.revision,
                engine=parsed.engine,
                license=parsed.license,
                total_bytes=parsed.total_bytes,
                min_memory_mb=parsed.min_memory_mb,
                hash_verified=True,
                checked="sha256",
                mismatched_count=0,
                detail=f"ok files={len(parsed.files)}",
                hint="",
            )

        required_bytes = parsed.total_bytes + len(manifest_bytes) + _SPACE_HEADROOM_BYTES
        try:
            usage = shutil.disk_usage(staging_root)
        except OSError as error:
            raise _os_error_to_model_error(error, "disk-usage") from None
        if usage.free < required_bytes:
            raise ModelError(
                "no-space",
                f"insufficient disk space: need {required_bytes} bytes",
                hint="Free disk space and retry activation.",
            )

        staging_dir = staging_root / f"{parsed.id}+{secrets.token_hex(12)}"
        try:
            os.makedirs(staging_dir, mode=0o700, exist_ok=False)
        except OSError as error:
            raise _os_error_to_model_error(error, "staging-mkdir") from None

        staged_moved = False
        try:
            for idx, mf in enumerate(parsed.files):
                _copy_and_verify_file(source_path, staging_dir, mf, idx, fsync=fsync)

            manifest_dst = staging_dir / "manifest.json"
            mfd: int | None = None
            try:
                mfd = os.open(
                    str(manifest_dst),
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                    0o600,
                )
                _write_all(mfd, manifest_bytes)
                if fsync:
                    os.fsync(mfd)
            except OSError as error:
                raise _os_error_to_model_error(error, "manifest-write") from None
            finally:
                if mfd is not None:
                    os.close(mfd)

            if fsync:
                fsynced_dirs: set[Path] = {staging_dir}
                for mf in parsed.files:
                    parent = staging_dir.joinpath(*mf.path.split("/")).parent
                    while parent != staging_dir and parent not in fsynced_dirs:
                        fsynced_dirs.add(parent)
                        _fsync_dir(parent, required=True, context="staging-dir-fsync")
                        parent = parent.parent
                _fsync_dir(staging_dir, required=True, context="staging-dir-fsync")

            # Move completed, verified staging directory into store/<id>/<manifest_sha>
            trash_dir: Path | None = None
            try:
                if target_store.exists() or _is_symlink_path(target_store):
                    trash_dir = staging_root / f"{parsed.id}+replace+{secrets.token_hex(8)}"
                    os.rename(target_store, trash_dir)
                os.rename(staging_dir, target_store)
                staged_moved = True
            except OSError as error:
                if not staged_moved and trash_dir is not None and trash_dir.exists() and not target_store.exists():
                    try:
                        os.rename(trash_dir, target_store)
                    except OSError:
                        pass
                raise _os_error_to_model_error(error, "store-promote") from None
            finally:
                if staged_moved and trash_dir is not None and trash_dir.exists():
                    shutil.rmtree(trash_dir, ignore_errors=True)

            if fsync:
                _fsync_dir(store_model_dir, required=True, context="store-dir-fsync")

            # Only this final atomic replace switches the active model.
            _write_pointer_atomic(root_path, parsed.id, manifest_sha, fsync=fsync)
        except BaseException:
            if not staged_moved:
                shutil.rmtree(staging_dir, ignore_errors=True)
            raise

    return ModelReadiness(
        state="ready",
        model_id=parsed.id,
        revision=parsed.revision,
        engine=parsed.engine,
        license=parsed.license,
        total_bytes=parsed.total_bytes,
        min_memory_mb=parsed.min_memory_mb,
        hash_verified=True,
        checked="sha256",
        mismatched_count=0,
        detail=f"ok files={len(parsed.files)}",
        hint="",
    )


def remove_unused(root: str | Path, model_id: str, *, keep: int = 1) -> int:
    """Remove old inactive store revisions and orphan staging directories for ``model_id``.

    ``keep`` is the total number of store revisions to keep (newest first). The currently active
    revision is never deleted, even when ``keep == 0``. Refuses store deletion when the active
    pointer is corrupt or incompatible. Returns the number of removed directories.
    """
    clean_id = _validate_model_id(model_id)
    if type(keep) is not int or keep < 0:
        raise ValueError("keep must be a non-negative integer")

    root_path = Path(root)
    if not root_path.exists():
        return 0

    with _ModelLock(root_path, clean_id):
        ptr_state, active_sha, ptr_detail = _read_active_pointer(root_path, clean_id)
        if ptr_state == "corrupt":
            raise ModelError(
                "source-corrupt",
                f"active pointer is unreadable or corrupt ({ptr_detail}); refusing store cleanup",
                hint="Inspect or re-activate the model before removing unused revisions.",
            )
        if ptr_state == "incompatible":
            raise ModelError(
                "incompatible",
                f"active pointer is incompatible ({ptr_detail}); refusing store cleanup",
                hint="Upgrade the runtime before removing unused revisions.",
            )

        removed = _clean_orphan_staging(root_path, clean_id)

        store_model_dir = root_path / "store" / clean_id
        if not store_model_dir.is_dir():
            return removed

        inactive: list[tuple[float, Path]] = []
        active_present = False
        try:
            entries = list(store_model_dir.iterdir())
        except OSError as error:
            raise _os_error_to_model_error(error, "list-store") from None

        for entry in entries:
            if active_sha is not None and entry.name == active_sha:
                active_present = True
                continue
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                mtime = 0.0
            inactive.append((mtime, entry))

        # Keep the newest inactive revisions needed to reach ``keep`` total revisions.
        inactive_to_keep = max(0, keep - (1 if active_present else 0))
        inactive.sort(key=lambda item: (item[0], item[1].name), reverse=True)
        for _, entry in inactive[inactive_to_keep:]:
            try:
                if entry.is_symlink() or entry.is_file():
                    entry.unlink()
                else:
                    shutil.rmtree(entry)
                removed += 1
            except OSError as error:
                raise _os_error_to_model_error(error, "remove-unused") from None

        return removed


__all__ = [
    "MANIFEST_VERSION",
    "MAX_FILE_PATH_BYTES",
    "MAX_MANIFEST_BYTES",
    "MAX_MANIFEST_FILES",
    "ModelCheckMode",
    "ModelError",
    "ModelErrorCode",
    "ModelFile",
    "ModelManifest",
    "ModelReadiness",
    "ModelRequirements",
    "ModelState",
    "activate_model",
    "create_manifest",
    "current_platform",
    "manifest_digest",
    "model_path",
    "model_readiness",
    "parse_manifest",
    "remove_unused",
    "serialize_manifest",
]
