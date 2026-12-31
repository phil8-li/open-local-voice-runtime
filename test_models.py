"""Tests for local_voice_runtime.models: offline manifest, verification, atomic activation, readiness and zero-network proof."""

from __future__ import annotations

from array import array
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import traceback
import unittest
from unittest.mock import patch

from local_voice_runtime.contracts import (
    Commit,
    EngineInfo,
    LiveOptions,
    Partial,
    Recognition,
    join_transcript,
)
from local_voice_runtime.live import LiveSession
import local_voice_runtime.models as models_mod
from local_voice_runtime.models import (
    MANIFEST_VERSION,
    MAX_FILE_PATH_BYTES,
    MAX_MANIFEST_BYTES,
    MAX_MANIFEST_FILES,
    ModelError,
    ModelFile,
    ModelManifest,
    ModelReadiness,
    ModelRequirements,
    activate_model,
    create_manifest,
    current_platform,
    manifest_digest,
    model_path,
    model_readiness,
    parse_manifest,
    remove_unused,
    serialize_manifest,
)
from local_voice_runtime.review import (
    ReviewController,
    ReviewTerm,
    glossary_reviewer,
)

REPO_ROOT = Path(__file__).resolve().parent


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_model_dir(directory: Path, files: dict[str, bytes]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        target = directory.joinpath(*rel.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    return directory


def _make_manifest_json(**overrides: object) -> str:
    payload: dict[str, object] = {
        "version": 1,
        "id": "compact-en",
        "revision": "2026-01",
        "engine": "demo-engine",
        "format": "onnx",
        "license": "MIT",
        "files": [
            {
                "path": "model.bin",
                "size": 5,
                "sha256": _sha256_bytes(b"hello"),
            }
        ],
        "requires": {
            "platforms": [current_platform()],
            "memoryMb": 256,
        },
    }
    payload.update(overrides)
    return json.dumps(payload)


class ManifestTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_create_serialize_parse_roundtrip(self) -> None:
        src = _write_model_dir(
            self.tmp / "src",
            {
                "weights/encoder.bin": b"encoder-bytes-v1",
                "config.json": b'{"vocab": 100}',
                "tokens.txt": b"a\nb\nc\n",
            },
        )
        manifest = create_manifest(
            src,
            id="demo-model.1_a",
            revision="v1.0.0",
            engine="demo-engine",
            format="onnx",
            license="Apache-2.0",
            requires=ModelRequirements(platforms=(current_platform(),), memory_mb=512),
            source_url="https://example.invalid/models/demo-v1",
            languages=("en", "zh"),
        )
        self.assertEqual(manifest.version, MANIFEST_VERSION)
        self.assertEqual(manifest.id, "demo-model.1_a")
        self.assertEqual(manifest.revision, "v1.0.0")
        self.assertEqual(manifest.engine, "demo-engine")
        self.assertEqual(manifest.format, "onnx")
        self.assertEqual(manifest.license, "Apache-2.0")
        self.assertEqual(manifest.min_memory_mb, 512)
        self.assertEqual(manifest.requires.memory_mb, 512)
        self.assertEqual(manifest.languages, ("en", "zh"))
        self.assertEqual(manifest.source_url, "https://example.invalid/models/demo-v1")
        self.assertEqual(
            manifest.total_bytes,
            len(b"encoder-bytes-v1") + len(b'{"vocab": 100}') + len(b"a\nb\nc\n"),
        )
        self.assertEqual(
            [f.path for f in manifest.files],
            ["config.json", "tokens.txt", "weights/encoder.bin"],
        )

        serialized = serialize_manifest(manifest)
        parsed = parse_manifest(serialized)
        self.assertEqual(parsed, manifest)
        self.assertEqual(parse_manifest(serialized.encode("utf-8")), manifest)
        self.assertEqual(manifest_digest(parsed), manifest_digest(manifest))
        self.assertEqual(len(manifest_digest(manifest)), 64)

        raw_obj = json.loads(serialized)
        for entry in raw_obj["files"]:
            self.assertIn("size", entry)
            self.assertNotIn("size_bytes", entry)
            self.assertNotIn("sizeBytes", entry)

    def test_parse_accepts_size_and_memory_aliases_and_ignores_unknown_keys(self) -> None:
        h = _sha256_bytes(b"abc")
        for size_key in ("size", "size_bytes", "sizeBytes"):
            raw = json.dumps(
                {
                    "version": 1,
                    "id": "alias-test",
                    "revision": "r1",
                    "engine": "eng",
                    "format": "fmt",
                    "min_memory_mb": 384,
                    "extraTopLevel": {"nested": [1, 2, 3]},
                    "files": [{"path": "a.bin", size_key: 3, "sha256": h, "extraFile": True}],
                    "requires": {"extraReq": "ignored"},
                }
            )
            m = parse_manifest(raw)
            self.assertEqual(m.files[0].size, 3)
            self.assertEqual(m.total_bytes, 3)
            self.assertEqual(m.min_memory_mb, 384)
            self.assertEqual(m.requires.memory_mb, 384)

        # Conflicting size keys rejected
        bad_size = json.dumps(
            {
                "version": 1,
                "id": "alias-conflict",
                "revision": "r1",
                "engine": "eng",
                "format": "fmt",
                "files": [{"path": "a.bin", "size": 3, "sizeBytes": 4, "sha256": h}],
            }
        )
        with self.assertRaises(ModelError) as ctx:
            parse_manifest(bad_size)
        self.assertEqual(ctx.exception.code, "manifest-invalid")

        # Conflicting min_memory_mb and requires.memoryMb rejected
        bad_mem = json.dumps(
            {
                "version": 1,
                "id": "mem-conflict",
                "revision": "r1",
                "engine": "eng",
                "format": "fmt",
                "min_memory_mb": 256,
                "requires": {"memoryMb": 512},
                "files": [{"path": "a.bin", "size": 3, "sha256": h}],
            }
        )
        with self.assertRaises(ModelError) as ctx:
            parse_manifest(bad_mem)
        self.assertEqual(ctx.exception.code, "manifest-invalid")

    def test_unknown_version_is_incompatible_and_bad_version_is_invalid(self) -> None:
        for version in (0, 2, 99, -1):
            with self.subTest(version=version):
                with self.assertRaises(ModelError) as ctx:
                    parse_manifest(_make_manifest_json(version=version))
                self.assertEqual(ctx.exception.code, "incompatible")

        for bad_version in ("1", True, False, None, 1.0, [1]):
            with self.subTest(bad_version=bad_version):
                with self.assertRaises(ModelError) as ctx:
                    parse_manifest(_make_manifest_json(version=bad_version))
                self.assertEqual(ctx.exception.code, "manifest-invalid")

    def test_manifest_limits_and_invalid_ids_and_hashes(self) -> None:
        # > 1 MiB JSON rejected
        oversized = " " * (MAX_MANIFEST_BYTES + 1)
        with self.assertRaises(ModelError) as ctx:
            parse_manifest(oversized)
        self.assertEqual(ctx.exception.code, "manifest-invalid")
        with self.assertRaises(ModelError) as ctx:
            parse_manifest(oversized.encode("utf-8"))
        self.assertEqual(ctx.exception.code, "manifest-invalid")

        # > 4096 files rejected
        h = _sha256_bytes(b"")
        too_many = [{"path": f"f{i:05d}.bin", "size": 0, "sha256": h} for i in range(MAX_MANIFEST_FILES + 1)]
        with self.assertRaises(ModelError) as ctx:
            parse_manifest(_make_manifest_json(files=too_many))
        self.assertEqual(ctx.exception.code, "manifest-invalid")

        # Empty files list rejected
        with self.assertRaises(ModelError) as ctx:
            parse_manifest(_make_manifest_json(files=[]))
        self.assertEqual(ctx.exception.code, "manifest-invalid")

        # Invalid IDs
        for bad_id in (
            "",
            "Upper",
            "-dash",
            ".dot",
            "_under",
            "a/b",
            "a b",
            "a" * 129,
            "ok\n",
            "trailing.",
            "con",
            "nul.1",
            "com1",
            "lpt9",
        ):
            with self.subTest(bad_id=bad_id):
                with self.assertRaises(ModelError) as ctx:
                    parse_manifest(_make_manifest_json(id=bad_id))
                self.assertEqual(ctx.exception.code, "manifest-invalid")

        # Invalid sha256 or size or NaN
        for bad_sha in ("", "abc", "A" * 64, "g" * 64, "0" * 63, "0" * 65):
            with self.subTest(bad_sha=bad_sha):
                with self.assertRaises(ModelError) as ctx:
                    parse_manifest(_make_manifest_json(files=[{"path": "a.bin", "size": 1, "sha256": bad_sha}]))
                self.assertEqual(ctx.exception.code, "manifest-invalid")

        for bad_size in (-1, True, False, "5", 5.0, None):
            with self.subTest(bad_size=bad_size):
                with self.assertRaises(ModelError) as ctx:
                    parse_manifest(_make_manifest_json(files=[{"path": "a.bin", "size": bad_size, "sha256": h}]))
                self.assertEqual(ctx.exception.code, "manifest-invalid")

        with self.assertRaises(ModelError) as ctx:
            parse_manifest('{"version": 1, "id": "nan-test", "revision": "1", "engine": "e", "format": "f", "files": [{"path": "a", "size": NaN, "sha256": "' + h + '"}]}')
        self.assertEqual(ctx.exception.code, "manifest-invalid")

    def test_refused_path_attack_vectors(self) -> None:
        h = _sha256_bytes(b"x")
        bad_paths = [
            "",
            "/etc/passwd",
            "dir/",
            "a//b",
            ".",
            "..",
            "./model.bin",
            "a/./b",
            "a/../b",
            "a/..",
            "../secret",
            "a\\b.bin",
            "\\model.bin",
            "C:model.bin",
            "model.bin:ads",
            "a\x00b",
            "a\nb",
            "a\rb",
            "a\tb",
            "a\x1fb",
            "a\x7fb",
            "a\x85b",
            "model.",
            "model ",
            "dir./model.bin",
            "dir /model.bin",
            "CON",
            "con",
            "PRN",
            "AUX",
            "NUL",
            "COM1",
            "COM9",
            "LPT1",
            "LPT9",
            "con.txt",
            "con .txt",
            "CONIN$",
            "CONOUT$",
            "com\u00b9.bin",
            "lpt\u00b2.bin",
            "a?b",
            "a*b",
            "a<b",
            "sub/nul.bin",
            "sub/Com5.tar.gz",
            "manifest.json",
            "manifest.json/x",
            "MANIFEST.JSON",
            "Manifest.Json",
            "a" * (MAX_FILE_PATH_BYTES + 1),
            "中" * 171,  # 513 UTF-8 bytes even though len == 171
        ]
        for bad_path in bad_paths:
            with self.subTest(bad_path=bad_path):
                with self.assertRaises(ModelError) as ctx:
                    parse_manifest(_make_manifest_json(files=[{"path": bad_path, "size": 1, "sha256": h}]))
                self.assertEqual(ctx.exception.code, "manifest-invalid")

        # Duplicate / case-folded / NFC / file-vs-dir collisions
        collision_pairs = [
            ("model.bin", "model.bin"),
            ("Model.bin", "model.bin"),
            ("Sub/A.bin", "sub/a.bin"),
            ("caf\u00e9.bin", "cafe\u0301.bin"),
            ("CAF\u00c9.bin", "cafe\u0301.bin"),
            ("a/b", "a/b/c"),
            ("a/b/c", "a/b"),
            ("A/B", "a/b/c"),
            ("dir/caf\u00e9", "dir/cafe\u0301/file.bin"),
        ]
        for p1, p2 in collision_pairs:
            with self.subTest(collision=(p1, p2)):
                with self.assertRaises(ModelError) as ctx:
                    parse_manifest(
                        _make_manifest_json(
                            files=[
                                {"path": p1, "size": 1, "sha256": h},
                                {"path": p2, "size": 1, "sha256": h},
                            ]
                        )
                    )
                self.assertEqual(ctx.exception.code, "manifest-invalid")

    def test_create_manifest_follows_source_symlinks(self) -> None:
        if sys.platform == "win32":
            self.skipTest("Symlink creation requires elevated privileges on Windows")
        blobs = self.tmp / "blobs"
        blobs.mkdir()
        real_blob = blobs / "abcdef123456"
        real_blob.write_bytes(b"real-weight-bytes")

        src = self.tmp / "cache_snapshot"
        src.mkdir()
        (src / "model.bin").symlink_to(real_blob)
        (src / "config.json").write_bytes(b"{}")

        m = create_manifest(
            src,
            id="linked-model",
            revision="r1",
            engine="demo",
            format="onnx",
            min_memory_mb=128,
        )
        by_path = {f.path: f for f in m.files}
        self.assertEqual(by_path["model.bin"].size, len(b"real-weight-bytes"))
        self.assertEqual(by_path["model.bin"].sha256, _sha256_bytes(b"real-weight-bytes"))
        self.assertEqual(m.min_memory_mb, 128)

    def test_create_manifest_rejects_broken_symlink_cycle_empty_and_reserved(self) -> None:
        empty = self.tmp / "empty-dir"
        empty.mkdir()
        with self.assertRaises(ModelError) as ctx:
            create_manifest(empty, id="empty-m", revision="r1", engine="demo", format="onnx")
        self.assertEqual(ctx.exception.code, "manifest-invalid")

        has_manifest = _write_model_dir(self.tmp / "has-manifest", {"manifest.json": b"{}"})
        with self.assertRaises(ModelError) as ctx:
            create_manifest(has_manifest, id="res-m", revision="r1", engine="demo", format="onnx")
        self.assertEqual(ctx.exception.code, "manifest-invalid")

        # Direct construction with invalid model ID rejected by serialize_manifest
        bad_direct = ModelManifest(
            version=1,
            id="../escape",
            revision="r1",
            engine="demo",
            format="onnx",
            files=(ModelFile("a.bin", 1, _sha256_bytes(b"a")),),
        )
        with self.assertRaises(ModelError) as ctx:
            serialize_manifest(bad_direct)
        self.assertEqual(ctx.exception.code, "manifest-invalid")

        if sys.platform != "win32":
            broken = self.tmp / "broken-link-dir"
            broken.mkdir()
            (broken / "model.bin").symlink_to(self.tmp / "does-not-exist.bin")
            with self.assertRaises(ModelError) as ctx:
                create_manifest(broken, id="broken-m", revision="r1", engine="demo", format="onnx")
            self.assertEqual(ctx.exception.code, "source-incomplete")

            cycle = self.tmp / "cycle-dir"
            cycle.mkdir()
            (cycle / "model.bin").write_bytes(b"ok")
            (cycle / "loop").symlink_to(cycle)
            with self.assertRaises(ModelError) as ctx:
                create_manifest(cycle, id="cycle-m", revision="r1", engine="demo", format="onnx")
            self.assertEqual(ctx.exception.code, "source-corrupt")


class ReadinessAndActivationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "model_store_root"

    def _build_source(
        self,
        name: str,
        files: dict[str, bytes],
        *,
        model_id: str = "demo-asr",
        revision: str = "v1",
        engine: str = "demo-engine",
        license: str = "MIT",
        min_memory_mb: int | None = 256,
        platforms: tuple[str, ...] = (),
    ) -> tuple[Path, ModelManifest]:
        src = _write_model_dir(self.tmp / name, files)
        req = ModelRequirements(platforms=platforms, memory_mb=min_memory_mb)
        manifest = create_manifest(
            src,
            id=model_id,
            revision=revision,
            engine=engine,
            format="onnx",
            license=license,
            requires=req,
        )
        return src, manifest

    def test_readiness_missing_ready_size_vs_deep_and_model_path(self) -> None:
        # Missing before anything is activated (even if root doesn't exist yet)
        missing = model_readiness(self.root, "demo-asr")
        self.assertEqual(missing.state, "missing")
        self.assertEqual(missing.model_id, "demo-asr")
        self.assertIsNone(missing.revision)
        self.assertIsNone(missing.engine)
        self.assertIsNone(missing.license)
        self.assertIsNone(missing.total_bytes)
        self.assertIsNone(missing.min_memory_mb)
        self.assertFalse(missing.hash_verified)
        self.assertEqual(missing.checked, "none")
        self.assertEqual(missing.mismatched_count, 0)
        self.assertTrue(missing.hint)
        with self.assertRaises(ModelError) as ctx:
            model_path(self.root, "demo-asr")
        self.assertEqual(ctx.exception.code, "source-incomplete")

        # Activate v1
        src, manifest = self._build_source(
            "src-v1",
            {"model.bin": b"weights-v1-0123456789", "sub/vocab.txt": b"a\nb\n"},
            revision="v1",
            license="Apache-2.0",
            min_memory_mb=512,
        )
        activated = activate_model(self.root, src, manifest)
        self.assertEqual(activated.state, "ready")
        self.assertEqual(activated.revision, "v1")
        self.assertEqual(activated.engine, "demo-engine")
        self.assertEqual(activated.license, "Apache-2.0")
        self.assertEqual(activated.total_bytes, manifest.total_bytes)
        self.assertEqual(activated.min_memory_mb, 512)
        self.assertTrue(activated.hash_verified)
        self.assertEqual(activated.checked, "sha256")
        self.assertEqual(activated.mismatched_count, 0)

        # Fast check: size only -> hash_verified MUST be False
        fast = model_readiness(self.root, "demo-asr", deep=False)
        self.assertEqual(fast.state, "ready")
        self.assertEqual(fast.checked, "size")
        self.assertFalse(fast.hash_verified)
        self.assertEqual(fast.total_bytes, manifest.total_bytes)
        self.assertEqual(fast.min_memory_mb, 512)

        # Deep check: SHA-256 -> hash_verified MUST be True
        deep = model_readiness(self.root, "demo-asr", deep=True)
        self.assertEqual(deep.state, "ready")
        self.assertEqual(deep.checked, "sha256")
        self.assertTrue(deep.hash_verified)

        # model_path returns active verified store directory
        active_dir = model_path(self.root, "demo-asr", deep=True)
        self.assertTrue(active_dir.is_dir())
        self.assertEqual((active_dir / "model.bin").read_bytes(), b"weights-v1-0123456789")
        self.assertEqual((active_dir / "sub" / "vocab.txt").read_bytes(), b"a\nb\n")

        # Idempotent re-activation of exact same manifest works without error
        again = activate_model(self.root, src, manifest)
        self.assertEqual(again.state, "ready")
        self.assertTrue(again.hash_verified)
        self.assertEqual(model_path(self.root, "demo-asr"), active_dir)

    def test_readiness_detects_incomplete_corrupt_and_incompatible(self) -> None:
        src, manifest = self._build_source(
            "src-states",
            {"model.bin": b"0123456789", "vocab.txt": b"hello"},
            revision="v1",
            min_memory_mb=512,
            platforms=(current_platform(),),
        )
        activate_model(self.root, src, manifest)
        store_dir = model_path(self.root, "demo-asr")

        # Incompatible memory
        low_mem = model_readiness(self.root, "demo-asr", available_memory_mb=256)
        self.assertEqual(low_mem.state, "incompatible")
        self.assertFalse(low_mem.hash_verified)
        self.assertEqual(low_mem.checked, "none")
        with self.assertRaises(ModelError) as ctx:
            model_path(self.root, "demo-asr", available_memory_mb=256)
        self.assertEqual(ctx.exception.code, "incompatible")

        # Incompatible platform
        bad_plat = model_readiness(self.root, "demo-asr", platform_id="plan9-mips")
        self.assertEqual(bad_plat.state, "incompatible")
        self.assertFalse(bad_plat.hash_verified)

        # Incompatible engine
        bad_eng = model_readiness(self.root, "demo-asr", allowed_engines=("other-engine",))
        self.assertEqual(bad_eng.state, "incompatible")

        # Flipped byte (same size): fast check sees ready(hash_verified=False), deep check sees corrupt!
        model_file = store_dir / "model.bin"
        original = model_file.read_bytes()
        flipped = bytes([original[0] ^ 0xFF]) + original[1:]
        model_file.write_bytes(flipped)

        fast_flipped = model_readiness(self.root, "demo-asr", deep=False)
        self.assertEqual(fast_flipped.state, "ready")
        self.assertEqual(fast_flipped.checked, "size")
        self.assertFalse(fast_flipped.hash_verified)

        deep_flipped = model_readiness(self.root, "demo-asr", deep=True)
        self.assertEqual(deep_flipped.state, "corrupt")
        self.assertEqual(deep_flipped.checked, "sha256")
        self.assertFalse(deep_flipped.hash_verified)
        self.assertEqual(deep_flipped.mismatched_count, 1)
        with self.assertRaises(ModelError) as ctx:
            model_path(self.root, "demo-asr", deep=True)
        self.assertEqual(ctx.exception.code, "source-corrupt")

        # Oversized file -> corrupt even with deep=False
        model_file.write_bytes(original + b"extra")
        over = model_readiness(self.root, "demo-asr", deep=False)
        self.assertEqual(over.state, "corrupt")
        self.assertEqual(over.mismatched_count, 1)

        # Truncated file -> incomplete
        model_file.write_bytes(original[:4])
        trunc = model_readiness(self.root, "demo-asr", deep=False)
        self.assertEqual(trunc.state, "incomplete")
        self.assertEqual(trunc.mismatched_count, 1)

        # Missing file -> incomplete
        model_file.unlink()
        absent = model_readiness(self.root, "demo-asr", deep=True)
        self.assertEqual(absent.state, "incomplete")
        self.assertEqual(absent.mismatched_count, 1)

        # Restore file, then tamper with manifest.json -> hash mismatch -> corrupt
        model_file.write_bytes(original)
        manifest_file = store_dir / "manifest.json"
        orig_manifest_bytes = manifest_file.read_bytes()
        manifest_file.write_bytes(orig_manifest_bytes + b" ")
        bad_manifest = model_readiness(self.root, "demo-asr", deep=False)
        self.assertEqual(bad_manifest.state, "corrupt")
        self.assertEqual(bad_manifest.mismatched_count, 1)
        manifest_file.write_bytes(orig_manifest_bytes)

        # Tamper with active pointer JSON -> corrupt
        pointer = self.root / "active" / "demo-asr.json"
        orig_pointer = pointer.read_bytes()
        pointer.write_bytes(b"{not-json")
        bad_ptr = model_readiness(self.root, "demo-asr")
        self.assertEqual(bad_ptr.state, "corrupt")

        # Pointer with unknown version -> incompatible
        pointer.write_bytes(json.dumps({"version": 2, "manifest": "0" * 64}).encode("utf-8"))
        ptr_v2 = model_readiness(self.root, "demo-asr")
        self.assertEqual(ptr_v2.state, "incompatible")
        pointer.write_bytes(orig_pointer)

        # Symlink placed inside store (file or parent dir) -> corrupt (never follow symlinks in store!)
        if sys.platform != "win32":
            outside = self.tmp / "outside.bin"
            outside.write_bytes(original)
            model_file.unlink()
            model_file.symlink_to(outside)
            sym_res = model_readiness(self.root, "demo-asr", deep=True)
            self.assertEqual(sym_res.state, "corrupt")
            model_file.unlink()
            model_file.write_bytes(original)

        # Manifest v2 on disk with matching pointer hash -> incompatible
        v2_bytes = json.dumps({"version": 2, "id": "demo-asr"}).encode("utf-8")
        v2_sha = _sha256_bytes(v2_bytes)
        v2_dir = self.root / "store" / "demo-asr" / v2_sha
        v2_dir.mkdir(parents=True)
        (v2_dir / "manifest.json").write_bytes(v2_bytes)
        pointer.write_bytes(json.dumps({"version": 1, "manifest": v2_sha}).encode("utf-8"))
        self.assertEqual(model_readiness(self.root, "demo-asr").state, "incompatible")

        # Manifest with mismatched model ID on disk (matching pointer hash) -> corrupt
        other_src, other_m = self._build_source("other-id", {"model.bin": b"abc"}, model_id="other-asr")
        other_bytes = serialize_manifest(other_m).encode("utf-8")
        other_sha = _sha256_bytes(other_bytes)
        wrong_id_dir = self.root / "store" / "demo-asr" / other_sha
        wrong_id_dir.mkdir(parents=True)
        (wrong_id_dir / "manifest.json").write_bytes(other_bytes)
        pointer.write_bytes(json.dumps({"version": 1, "manifest": other_sha}).encode("utf-8"))
        self.assertEqual(model_readiness(self.root, "demo-asr").state, "corrupt")
        pointer.write_bytes(orig_pointer)

        # Corrupt existing store entry is repaired cleanly by re-activating from good source
        model_file.write_bytes(flipped)
        self.assertEqual(model_readiness(self.root, "demo-asr", deep=True).state, "corrupt")
        repaired = activate_model(self.root, src, manifest)
        self.assertEqual(repaired.state, "ready")
        self.assertTrue(repaired.hash_verified)
        self.assertEqual(model_readiness(self.root, "demo-asr", deep=True).state, "ready")

    def test_deep_readiness_detects_unlisted_extra_files_and_ignores_dotfiles(self) -> None:
        src, manifest = self._build_source("extra-src", {"model.bin": b"weights-ok"}, revision="v1")
        activate_model(self.root, src, manifest)
        store_dir = model_path(self.root, "demo-asr", deep=True)

        # Exact .DS_Store OS metadata does not break verified readiness
        (store_dir / ".DS_Store").write_bytes(b"meta")
        ok_dot = model_readiness(self.root, "demo-asr", deep=True)
        self.assertEqual(ok_dot.state, "ready")
        self.assertTrue(ok_dot.hash_verified)

        # Dotfiles matching wildcard weight globs (e.g. ._model.safetensors) MUST fail deep readiness!
        dot_weight = store_dir / "._model.safetensors"
        dot_weight.write_bytes(b"appledouble")
        bad_dot = model_readiness(self.root, "demo-asr", deep=True)
        self.assertEqual(bad_dot.state, "corrupt")
        self.assertFalse(bad_dot.hash_verified)
        self.assertEqual(bad_dot.mismatched_count, 1)
        dot_weight.unlink()

        # An unlisted file (e.g. extra.safetensors) MUST fail deep readiness as corrupt!
        extra_file = store_dir / "extra.safetensors"
        extra_file.write_bytes(b"unverified-weights")
        bad_extra = model_readiness(self.root, "demo-asr", deep=True)
        self.assertEqual(bad_extra.state, "corrupt")
        self.assertFalse(bad_extra.hash_verified)
        self.assertEqual(bad_extra.mismatched_count, 1)

        # Re-activating from clean source replaces the polluted store dir cleanly
        repaired = activate_model(self.root, src, manifest)
        self.assertEqual(repaired.state, "ready")
        self.assertTrue(repaired.hash_verified)
        self.assertFalse((model_path(self.root, "demo-asr", deep=True) / "extra.safetensors").exists())

    def test_fifo_in_source_fails_fast_without_hanging(self) -> None:
        if not hasattr(os, "mkfifo"):
            self.skipTest("mkfifo is unavailable on this platform")
        src1, m1 = self._build_source("fifo-v1", {"model.bin": b"good-v1"}, revision="v1")
        activate_model(self.root, src1, m1)

        fifo_dir = self.tmp / "fifo-src"
        fifo_dir.mkdir()
        os.mkfifo(fifo_dir / "model.bin")

        # create_manifest rejects FIFO immediately without hanging
        with self.assertRaises(ModelError) as ctx:
            create_manifest(fifo_dir, id="demo-asr", revision="v2", engine="demo-engine", format="onnx")
        self.assertEqual(ctx.exception.code, "source-corrupt")

        # activate_model rejects FIFO immediately without hanging and keeps v1 intact
        m2 = ModelManifest(
            version=1,
            id="demo-asr",
            revision="v2",
            engine="demo-engine",
            format="onnx",
            files=(ModelFile("model.bin", 7, _sha256_bytes(b"good-v1")),),
        )
        with self.assertRaises(ModelError) as ctx2:
            activate_model(self.root, fifo_dir, m2)
        self.assertEqual(ctx2.exception.code, "source-corrupt")
        self.assertEqual(model_readiness(self.root, "demo-asr", deep=True).revision, "v1")

    def test_transient_read_error_in_existing_store_does_not_replace_healthy_active_dir(self) -> None:
        src, manifest = self._build_source("transient-src", {"model.bin": b"healthy"}, revision="v1")
        activate_model(self.root, src, manifest)
        store_dir = model_path(self.root, "demo-asr", deep=True)

        real_open = os.open

        def transient_store_eio(path: str, flags: int, *args: object) -> int:
            if str(store_dir) in str(path) and str(path).endswith("model.bin"):
                raise OSError(errno.EIO, "transient disk error", str(path))
            return real_open(path, flags, *args)  # type: ignore[arg-type]

        with patch("os.open", side_effect=transient_store_eio):
            with self.assertRaises(ModelError) as ctx:
                activate_model(self.root, src, manifest)
            self.assertEqual(ctx.exception.code, "io-failed")

        # Active store directory was NOT moved aside or deleted
        self.assertEqual(model_readiness(self.root, "demo-asr", deep=True).state, "ready")
        self.assertEqual(model_path(self.root, "demo-asr", deep=True), store_dir)

    def test_multi_file_mismatched_counts_and_to_dict(self) -> None:
        src, manifest = self._build_source(
            "multi-src",
            {"a.bin": b"aaaa", "b.bin": b"bbbb", "sub/c.bin": b"cccc"},
            revision="v1",
        )
        res = activate_model(self.root, src, manifest)
        as_dict = res.to_dict()
        self.assertEqual(json.loads(json.dumps(as_dict)), as_dict)
        self.assertEqual(as_dict["state"], "ready")
        self.assertEqual(as_dict["hash_verified"], True)
        self.assertEqual(as_dict["total_bytes"], 12)

        store_dir = model_path(self.root, "demo-asr")
        # Corrupt 2 of 3 files by flipping a byte
        (store_dir / "a.bin").write_bytes(b"Xaaa")
        (store_dir / "sub" / "c.bin").write_bytes(b"Xccc")
        r_corrupt = model_readiness(self.root, "demo-asr", deep=True)
        self.assertEqual(r_corrupt.state, "corrupt")
        self.assertEqual(r_corrupt.mismatched_count, 2)

        # Replace sub/ directory with a symlink -> corrupt
        if sys.platform != "win32":
            (store_dir / "a.bin").write_bytes(b"aaaa")
            ext_dir = self.tmp / "ext_sub"
            ext_dir.mkdir()
            (ext_dir / "c.bin").write_bytes(b"cccc")
            shutil.rmtree(store_dir / "sub")
            (store_dir / "sub").symlink_to(ext_dir)
            r_symdir = model_readiness(self.root, "demo-asr", deep=True)
            self.assertEqual(r_symdir.state, "corrupt")
            self.assertEqual(r_symdir.mismatched_count, 1)

        # Make 2 files missing/truncated -> incomplete with mismatched_count=2
        (store_dir / "a.bin").unlink()
        (store_dir / "b.bin").write_bytes(b"b")
        r_inc = model_readiness(self.root, "demo-asr", deep=False)
        self.assertEqual(r_inc.state, "incomplete")
        self.assertGreaterEqual(r_inc.mismatched_count, 2)

    def test_store_never_creates_symlinks_even_when_source_uses_symlinks(self) -> None:
        if sys.platform == "win32":
            self.skipTest("Symlink creation requires elevated privileges on Windows")
        blob = self.tmp / "blob.bin"
        blob.write_bytes(b"content-addressed-cache-blob")
        src = self.tmp / "src-symlink"
        src.mkdir()
        (src / "model.bin").symlink_to(blob)

        manifest = create_manifest(src, id="linked-asr", revision="v1", engine="demo", format="onnx")
        activate_model(self.root, src, manifest)
        store_dir = model_path(self.root, "linked-asr", deep=True)
        stored_file = store_dir / "model.bin"
        self.assertFalse(stored_file.is_symlink())
        self.assertEqual(stored_file.read_bytes(), b"content-addressed-cache-blob")

        # Deleting the original blob does not break the activated model
        blob.unlink()
        self.assertEqual(model_readiness(self.root, "linked-asr", deep=True).state, "ready")

    def test_failed_v2_activations_never_clobber_working_v1(self) -> None:
        src1, m1 = self._build_source("v1", {"a.bin": b"v1-aaa", "b.bin": b"v1-bbb"}, revision="v1")
        activate_model(self.root, src1, m1)
        v1_path = model_path(self.root, "demo-asr", deep=True)

        # 1. Corrupt hash in source
        src_corrupt, m_corrupt = self._build_source("v2-corrupt", {"a.bin": b"v2-aaa", "b.bin": b"v2-bbb"}, revision="v2-corrupt")
        (src_corrupt / "b.bin").write_bytes(b"v2-XXX")
        with self.assertRaises(ModelError) as ctx:
            activate_model(self.root, src_corrupt, m_corrupt)
        self.assertEqual(ctx.exception.code, "source-corrupt")

        # 2. Truncated file in source
        src_trunc, m_trunc = self._build_source("v2-trunc", {"a.bin": b"v2-aaa", "b.bin": b"v2-bbb"}, revision="v2-trunc")
        (src_trunc / "b.bin").write_bytes(b"v2")
        with self.assertRaises(ModelError) as ctx:
            activate_model(self.root, src_trunc, m_trunc)
        self.assertEqual(ctx.exception.code, "source-incomplete")

        # 3. Missing file in source
        src_miss, m_miss = self._build_source("v2-miss", {"a.bin": b"v2-aaa", "b.bin": b"v2-bbb"}, revision="v2-miss")
        (src_miss / "b.bin").unlink()
        with self.assertRaises(ModelError) as ctx:
            activate_model(self.root, src_miss, m_miss)
        self.assertEqual(ctx.exception.code, "source-incomplete")

        # 4. Oversized file in source
        src_over, m_over = self._build_source("v2-over", {"a.bin": b"v2-aaa", "b.bin": b"v2-bbb"}, revision="v2-over")
        (src_over / "b.bin").write_bytes(b"v2-bbb-extra")
        with self.assertRaises(ModelError) as ctx:
            activate_model(self.root, src_over, m_over)
        self.assertEqual(ctx.exception.code, "source-corrupt")

        # 5. Pre-flight ENOSPC via disk_usage
        src_ok, m_ok = self._build_source("v2-ok", {"a.bin": b"v2-aaa", "b.bin": b"v2-bbb"}, revision="v2-ok")
        with patch("shutil.disk_usage", return_value=shutil._ntuple_diskusage(1000, 999, 1)):
            with self.assertRaises(ModelError) as ctx:
                activate_model(self.root, src_ok, m_ok)
            self.assertEqual(ctx.exception.code, "no-space")

        # 6. Mid-copy ENOSPC via os.write
        real_write = os.write
        calls = {"n": 0}

        def fail_second_write(fd: int, data: bytes) -> int:
            calls["n"] += 1
            if calls["n"] >= 2:
                raise OSError(errno.ENOSPC, "No space left on device")
            return real_write(fd, data)

        with patch("os.write", side_effect=fail_second_write):
            with self.assertRaises(ModelError) as ctx:
                activate_model(self.root, src_ok, m_ok)
            self.assertEqual(ctx.exception.code, "no-space")

        # 7. Incompatible platform/memory
        with self.assertRaises(ModelError) as ctx:
            activate_model(self.root, src_ok, m_ok, available_memory_mb=64)
        self.assertEqual(ctx.exception.code, "incompatible")

        # 8. Source mutated between stat/copy and staged re-read verification -> caught as source-corrupt
        real_read = os.read
        tampered = {"done": False}

        def mutate_read(fd: int, n: int) -> bytes:
            data = real_read(fd, n)
            if not tampered["done"] and data == b"v2-aaa":
                tampered["done"] = True
                return b"v2-ZZZ"
            return data

        with patch("os.read", side_effect=mutate_read):
            with self.assertRaises(ModelError) as ctx:
                activate_model(self.root, src_ok, m_ok)
            self.assertEqual(ctx.exception.code, "source-corrupt")

        # Verify v1 is 100% untouched, active, deeply verified, and staging is clean!
        st = model_readiness(self.root, "demo-asr", deep=True)
        self.assertEqual(st.state, "ready")
        self.assertEqual(st.revision, "v1")
        self.assertTrue(st.hash_verified)
        self.assertEqual(model_path(self.root, "demo-asr", deep=True), v1_path)
        staging = self.root / "staging"
        self.assertEqual(list(staging.iterdir()) if staging.exists() else [], [])

    def test_remove_unused_cleans_inactive_and_orphan_staging_keeps_active(self) -> None:
        # Non-existent root returns 0 without creating directories
        self.assertEqual(remove_unused(self.root, "demo-asr"), 0)
        self.assertFalse(self.root.exists())

        src1, m1 = self._build_source("ru-v1", {"model.bin": b"v1-data"}, revision="v1")
        src2, m2 = self._build_source("ru-v2", {"model.bin": b"v2-data"}, revision="v2")
        src3, m3 = self._build_source("ru-v3", {"model.bin": b"v3-data"}, revision="v3")

        activate_model(self.root, src1, m1)
        activate_model(self.root, src2, m2)
        activate_model(self.root, src3, m3)

        # Create an orphan staging directory for demo-asr and one for another model
        orphan_mine = self.root / "staging" / "demo-asr+orphan123"
        orphan_mine.mkdir(parents=True)
        (orphan_mine / "part.bin").write_bytes(b"junk")

        orphan_other = self.root / "staging" / "other-model+orphan456"
        orphan_other.mkdir(parents=True)
        (orphan_other / "part.bin").write_bytes(b"other")

        # keep=2 retains active (v3) + 1 most recent inactive (v2), removes v1 + orphan_mine
        removed = remove_unused(self.root, "demo-asr", keep=2)
        self.assertEqual(removed, 2)  # 1 store rev + 1 orphan staging dir
        self.assertFalse(orphan_mine.exists())
        self.assertTrue(orphan_other.exists())  # Untouched: belongs to another model!
        self.assertEqual(len(list((self.root / "store" / "demo-asr").iterdir())), 2)

        # keep=1 removes remaining inactive revision (v2), keeping only active (v3)
        removed2 = remove_unused(self.root, "demo-asr", keep=1)
        self.assertEqual(removed2, 1)
        self.assertEqual(len(list((self.root / "store" / "demo-asr").iterdir())), 1)

        # keep=0 STILL never deletes the active revision!
        self.assertEqual(remove_unused(self.root, "demo-asr", keep=0), 0)
        st = model_readiness(self.root, "demo-asr", deep=True)
        self.assertEqual(st.state, "ready")
        self.assertEqual(st.revision, "v3")
        self.assertTrue(st.hash_verified)

    def test_remove_unused_refuses_store_cleanup_on_corrupt_or_unreadable_pointer(self) -> None:
        src1, m1 = self._build_source("ru-err-v1", {"model.bin": b"v1-data"}, revision="v1")
        src2, m2 = self._build_source("ru-err-v2", {"model.bin": b"v2-data"}, revision="v2")
        activate_model(self.root, src1, m1)
        activate_model(self.root, src2, m2)
        store_dir = self.root / "store" / "demo-asr"
        self.assertEqual(len(list(store_dir.iterdir())), 2)

        pointer = self.root / "active" / "demo-asr.json"
        orig_pointer = pointer.read_bytes()

        # 1. Corrupt pointer + keep=0 MUST refuse and preserve all store revisions
        pointer.write_bytes(b"{corrupt")
        with self.assertRaises(ModelError) as ctx:
            remove_unused(self.root, "demo-asr", keep=0)
        self.assertEqual(ctx.exception.code, "source-corrupt")
        self.assertEqual(len(list(store_dir.iterdir())), 2)

        # 2. Incompatible pointer version + keep=0 MUST refuse and preserve all store revisions
        pointer.write_bytes(json.dumps({"version": 2, "manifest": "0" * 64}).encode("utf-8"))
        with self.assertRaises(ModelError) as ctx:
            remove_unused(self.root, "demo-asr", keep=0)
        self.assertEqual(ctx.exception.code, "incompatible")
        self.assertEqual(len(list(store_dir.iterdir())), 2)

        # 3. Transient unreadable pointer (EACCES/EIO) + keep=0 MUST refuse and preserve all store revisions
        pointer.write_bytes(orig_pointer)
        real_open = os.open

        def deny_pointer_open(path: str, flags: int, *args: object) -> int:
            if str(path).endswith("demo-asr.json"):
                raise OSError(errno.EIO, "transient read error", str(path))
            return real_open(path, flags, *args)  # type: ignore[arg-type]

        with patch("os.open", side_effect=deny_pointer_open):
            with self.assertRaises(ModelError) as ctx:
                remove_unused(self.root, "demo-asr", keep=0)
            self.assertEqual(ctx.exception.code, "source-corrupt")
        self.assertEqual(len(list(store_dir.iterdir())), 2)
        self.assertEqual(model_readiness(self.root, "demo-asr", deep=True).revision, "v2")

    def test_dotted_model_ids_do_not_collide_in_staging_or_pointer_cleanup(self) -> None:
        src_small, m_small = self._build_source("dot-small", {"model.bin": b"small-v1"}, model_id="small", revision="v1")
        src_en, m_en = self._build_source("dot-small-en", {"model.bin": b"small-en-v1"}, model_id="small.en", revision="v1")

        # Pre-populate active staging and temp pointer for "small.en"
        en_staging = self.root / "staging" / "small.en+inprogress123"
        en_staging.mkdir(parents=True)
        (en_staging / "model.bin").write_bytes(b"in-flight")
        en_tmp_ptr = self.root / "active" / ".small.en+inprogress123.tmp"
        en_tmp_ptr.parent.mkdir(parents=True, exist_ok=True)
        en_tmp_ptr.write_bytes(b"{}")

        # Activating and cleaning "small" MUST NOT touch "small.en"'s staging dir or temp pointer!
        activate_model(self.root, src_small, m_small)
        remove_unused(self.root, "small", keep=1)
        self.assertTrue(en_staging.exists())
        self.assertTrue(en_tmp_ptr.exists())

        # Activating "small.en" cleans up its own staging & temp pointer cleanly
        activate_model(self.root, src_en, m_en)
        self.assertFalse(en_staging.exists())
        self.assertFalse(en_tmp_ptr.exists())
        self.assertEqual(model_readiness(self.root, "small", deep=True).state, "ready")
        self.assertEqual(model_readiness(self.root, "small.en", deep=True).state, "ready")

    def test_dir_fsync_enospc_eio_fails_pre_switch_and_einval_is_tolerated(self) -> None:
        if sys.platform == "win32":
            self.skipTest("Directory fsync is POSIX-only")
        src1, m1 = self._build_source("fsync-v1", {"model.bin": b"v1-data"}, revision="v1")
        src2, m2 = self._build_source("fsync-v2", {"model.bin": b"v2-data"}, revision="v2")
        activate_model(self.root, src1, m1)
        v1_path = model_path(self.root, "demo-asr", deep=True)

        real_fsync = os.fsync

        def is_dir_fd(fd: int) -> bool:
            return stat.S_ISDIR(os.fstat(fd).st_mode)

        # Pre-switch directory ENOSPC -> fails with no-space and preserves v1
        def dir_enospc(fd: int) -> None:
            if is_dir_fd(fd):
                raise OSError(errno.ENOSPC, "No space left on device")
            real_fsync(fd)

        with patch("os.fsync", side_effect=dir_enospc):
            with self.assertRaises(ModelError) as ctx:
                activate_model(self.root, src2, m2, fsync=True)
            self.assertEqual(ctx.exception.code, "no-space")
        self.assertEqual(model_readiness(self.root, "demo-asr", deep=True).revision, "v1")
        self.assertEqual(model_path(self.root, "demo-asr", deep=True), v1_path)

        # Pre-switch store-dir ENOSPC (after staging rename into store) -> fails with no-space,
        # preserves v1, and retrying under the same persistent failure MUST NOT bypass via fast path!
        store_dir_calls = {"n": 0}

        def store_dir_enospc(fd: int) -> None:
            if is_dir_fd(fd):
                store_dir_calls["n"] += 1
                # Attempt 1: 1=staging_dir (ok), 2=store_model_dir (ENOSPC).
                # Attempt 2 (fast path): 3+=target_store/store_model_dir (still ENOSPC).
                if store_dir_calls["n"] >= 2:
                    raise OSError(errno.ENOSPC, "No space left on device")
            real_fsync(fd)

        with patch("os.fsync", side_effect=store_dir_enospc):
            with self.assertRaises(ModelError) as ctx:
                activate_model(self.root, src2, m2, fsync=True)
            self.assertEqual(ctx.exception.code, "no-space")
            self.assertEqual(model_readiness(self.root, "demo-asr", deep=True).revision, "v1")
            # Retry while store-dir fsync still fails MUST still raise no-space and keep v1!
            with self.assertRaises(ModelError) as ctx2:
                activate_model(self.root, src2, m2, fsync=True)
            self.assertEqual(ctx2.exception.code, "no-space")
        self.assertEqual(model_readiness(self.root, "demo-asr", deep=True).revision, "v1")
        self.assertEqual(model_path(self.root, "demo-asr", deep=True), v1_path)

        # Pre-switch directory EIO -> fails with io-failed and preserves v1
        def dir_eio(fd: int) -> None:
            if is_dir_fd(fd):
                raise OSError(errno.EIO, "Input/output error")
            real_fsync(fd)

        with patch("os.fsync", side_effect=dir_eio):
            with self.assertRaises(ModelError) as ctx:
                activate_model(self.root, src2, m2, fsync=True)
            self.assertEqual(ctx.exception.code, "io-failed")
        self.assertEqual(model_readiness(self.root, "demo-asr", deep=True).revision, "v1")

        # Unsupported directory fsync (EINVAL) -> tolerated and succeeds
        def dir_einval(fd: int) -> None:
            if is_dir_fd(fd):
                raise OSError(errno.EINVAL, "Invalid argument")
            real_fsync(fd)

        with patch("os.fsync", side_effect=dir_einval):
            res = activate_model(self.root, src2, m2, fsync=True)
            self.assertEqual(res.state, "ready")
            self.assertEqual(res.revision, "v2")

        # Post-switch active-dir fsync EIO does not falsely report failure after pointer switched
        src3, m3 = self._build_source("fsync-v3", {"model.bin": b"v3-data"}, revision="v3")
        dir_calls = {"n": 0}

        def post_switch_dir_eio(fd: int) -> None:
            if is_dir_fd(fd):
                dir_calls["n"] += 1
                # 1=staging_dir, 2=store_model_dir, 3=active_dir (post-switch)
                if dir_calls["n"] >= 3:
                    raise OSError(errno.EIO, "post-switch active dir fsync failed")
            real_fsync(fd)

        with patch("os.fsync", side_effect=post_switch_dir_eio):
            res3 = activate_model(self.root, src3, m3, fsync=True)
            self.assertEqual(res3.state, "ready")
            self.assertEqual(res3.revision, "v3")
        self.assertEqual(model_readiness(self.root, "demo-asr", deep=True).revision, "v3")


class CrashAndConcurrencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "root"

    def test_child_process_killed_at_multiple_stages_preserves_v1(self) -> None:
        src1 = _write_model_dir(self.tmp / "v1", {"f1.bin": b"1" * 80000, "f2.bin": b"2" * 80000})
        m1 = create_manifest(src1, id="crash-asr", revision="v1", engine="demo", format="onnx")
        activate_model(self.root, src1, m1)
        v1_path = model_path(self.root, "crash-asr", deep=True)

        src2 = _write_model_dir(self.tmp / "v2", {"f1.bin": b"A" * 160000, "f2.bin": b"B" * 160000})
        m2 = create_manifest(src2, id="crash-asr", revision="v2", engine="demo", format="onnx")
        m2_json = serialize_manifest(m2)

        # Kill child at 4 distinct points during v2 activation:
        # 1. mid-copy (after first os.write chunk)
        # 2. later in copy (after 4th os.write chunk, inside file 2)
        # 3. right before manifest.json write (after files verified)
        # 4. right before os.replace switches active/<id>.json!
        stages = ("mid_copy_1", "mid_copy_2", "before_store_rename", "before_pointer_replace")
        for stage in stages:
            with self.subTest(stage=stage):
                script = f"""
import os, sys, time
sys.path.insert(0, {str(REPO_ROOT)!r})
from local_voice_runtime.models import activate_model

stage = {stage!r}
real_write = os.write
real_rename = os.rename
real_replace = os.replace
writes = [0]

def pause():
    print("PAUSED", flush=True)
    time.sleep(60)

def hook_write(fd, data):
    writes[0] += 1
    res = real_write(fd, data)
    if stage == "mid_copy_1" and writes[0] == 1:
        pause()
    if stage == "mid_copy_2" and writes[0] == 4:
        pause()
    return res

def hook_rename(src, dst):
    if stage == "before_store_rename":
        pause()
    return real_rename(src, dst)

def hook_replace(src, dst):
    if stage == "before_pointer_replace":
        pause()
    return real_replace(src, dst)

os.write = hook_write
os.rename = hook_rename
os.replace = hook_replace

activate_model({str(self.root)!r}, {str(src2)!r}, {m2_json!r}, fsync=False)
"""
                proc = subprocess.Popen(
                    [sys.executable, "-c", script],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                try:
                    assert proc.stdout is not None
                    line = proc.stdout.readline().strip()
                    if line != "PAUSED":
                        err_out = proc.stderr.read() if proc.stderr else ""
                        self.fail(f"Expected PAUSED at stage={stage}, got {line!r}, stderr={err_out!r}")
                    proc.kill()
                    proc.wait(timeout=5)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=5)
                    if proc.stdout is not None:
                        proc.stdout.close()
                    if proc.stderr is not None:
                        proc.stderr.close()

                # v1 MUST still be active and pass deep SHA-256 verification!
                st = model_readiness(self.root, "crash-asr", deep=True)
                self.assertEqual(st.state, "ready")
                self.assertEqual(st.revision, "v1")
                self.assertTrue(st.hash_verified)
                self.assertEqual(model_path(self.root, "crash-asr", deep=True), v1_path)

        # Now run a clean v2 activation: cleans up leftover staging dirs and temp pointers and switches atomically!
        res = activate_model(self.root, src2, m2, fsync=False)
        self.assertEqual(res.state, "ready")
        self.assertEqual(res.revision, "v2")
        self.assertTrue(res.hash_verified)
        staging = self.root / "staging"
        self.assertEqual(list(staging.iterdir()) if staging.exists() else [], [])
        active_tmps = [p for p in (self.root / "active").iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(active_tmps, [])

    def test_concurrent_activation_returns_busy(self) -> None:
        src = _write_model_dir(self.tmp / "busy-src", {"model.bin": b"hello" * 40000})
        m = create_manifest(src, id="busy-asr", revision="v1", engine="demo", format="onnx")
        m_json = serialize_manifest(m)

        script = f"""
import os, sys, time
sys.path.insert(0, {str(REPO_ROOT)!r})
from local_voice_runtime.models import activate_model

real_write = os.write
signaled = [False]

def hook_write(fd, data):
    res = real_write(fd, data)
    if not signaled[0]:
        signaled[0] = True
        print("HOLDING_LOCK", flush=True)
        sys.stdin.readline()
    return res

os.write = hook_write
activate_model({str(self.root)!r}, {str(src)!r}, {m_json!r}, fsync=False)
print("DONE", flush=True)
"""
        proc = subprocess.Popen(
            [sys.executable, "-c", script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdout is not None and proc.stdin is not None
            self.assertEqual(proc.stdout.readline().strip(), "HOLDING_LOCK")

            # Concurrent activation MUST fail with busy
            with self.assertRaises(ModelError) as ctx:
                activate_model(self.root, src, m, fsync=False)
            self.assertEqual(ctx.exception.code, "busy")

            # Concurrent remove_unused MUST also fail with busy
            with self.assertRaises(ModelError) as ctx:
                remove_unused(self.root, "busy-asr")
            self.assertEqual(ctx.exception.code, "busy")

            # Release child and verify it finishes cleanly
            proc.stdin.write("go\n")
            proc.stdin.flush()
            self.assertEqual(proc.stdout.readline().strip(), "DONE")
            self.assertEqual(proc.wait(timeout=10), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()

        self.assertEqual(model_readiness(self.root, "busy-asr", deep=True).state, "ready")


class PrivacyAndOfflineProofTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_no_local_paths_leak_in_errors_readiness_or_repr(self) -> None:
        secret_root_seg = "secret_root_mount_xyz_991"
        secret_src_seg = "private_download_folder_882"
        root = self.tmp / secret_root_seg
        src = _write_model_dir(self.tmp / secret_src_seg, {"model.bin": b"hello-world"})
        manifest = create_manifest(
            src,
            id="privacy-asr",
            revision="v1",
            engine="demo",
            format="onnx",
            min_memory_mb=256,
            source_url="https://example.invalid/private-token-url",
        )

        # Check manifest / file reprs
        for text in (repr(manifest), *(repr(f) for f in manifest.files)):
            self.assertNotIn(secret_root_seg, text)
            self.assertNotIn(secret_src_seg, text)
            self.assertNotIn("private-token-url", text)

        def assert_no_leak(obj: object) -> None:
            texts = [str(obj), repr(obj)]
            if isinstance(obj, ModelError):
                texts.extend([obj.detail, obj.hint])
                # Also verify formatted exception output (including __cause__/__context__) never leaks paths!
                self.assertIsNone(obj.__cause__)
                texts.append("".join(traceback.format_exception(type(obj), obj, obj.__traceback__)))
            elif isinstance(obj, ModelReadiness):
                texts.extend([obj.detail, obj.hint])
            for t in texts:
                self.assertNotIn(secret_root_seg, t)
                self.assertNotIn(secret_src_seg, t)
                self.assertNotIn(str(self.tmp), t)

        # Missing readiness & model_path error
        assert_no_leak(model_readiness(root, "privacy-asr"))
        with self.assertRaises(ModelError) as ctx:
            model_path(root, "privacy-asr")
        assert_no_leak(ctx.exception)

        # Missing source directory error
        with self.assertRaises(ModelError) as ctx:
            activate_model(root, self.tmp / secret_src_seg / "does-not-exist", manifest)
        assert_no_leak(ctx.exception)

        # Activate cleanly and check ready readiness
        res = activate_model(root, src, manifest)
        assert_no_leak(res)

        # Incompatible readiness & error
        assert_no_leak(model_readiness(root, "privacy-asr", available_memory_mb=16))
        with self.assertRaises(ModelError) as ctx:
            activate_model(root, src, manifest, available_memory_mb=16)
        assert_no_leak(ctx.exception)

        # Corrupt readiness & error
        store_file = model_path(root, "privacy-asr") / "model.bin"
        store_file.write_bytes(b"Xello-world")
        assert_no_leak(model_readiness(root, "privacy-asr", deep=True))
        with self.assertRaises(ModelError) as ctx:
            model_path(root, "privacy-asr", deep=True)
        assert_no_leak(ctx.exception)

        # Incomplete readiness
        store_file.write_bytes(b"hel")
        assert_no_leak(model_readiness(root, "privacy-asr", deep=False))

        # IO failure via patched os.open
        with patch("os.open", side_effect=OSError(errno.EACCES, "denied", str(root / "secret"))):
            with self.assertRaises(ModelError) as ctx:
                activate_model(root, src, manifest)
            assert_no_leak(ctx.exception)

    def test_models_module_imports_no_engines_or_network_modules(self) -> None:
        code = (
            "import json, sys; "
            f"sys.path.insert(0, {str(REPO_ROOT)!r}); "
            "import local_voice_runtime.models as m; "
            "r = m.model_readiness('/nonexistent-model-root-check', 'demo-asr'); "
            "forbidden = [name for name in ("
            "'local_voice_runtime.engines', 'local_voice_runtime.live', "
            "'local_voice_runtime.host', 'local_voice_runtime.vad', "
            "'socket', 'urllib', 'urllib.request', 'http', 'http.client', 'ssl'"
            ") if name in sys.modules]; "
            "print(json.dumps({'state': r.state, 'forbidden': forbidden}))"
        )
        out = subprocess.check_output([sys.executable, "-c", code], text=True)
        data = json.loads(out)
        self.assertEqual(data["state"], "missing")
        self.assertEqual(data["forbidden"], [])

    def test_full_offline_flow_zero_socket_calls(self) -> None:
        """F1 & F5: create_manifest -> activate -> readiness(deep=True) -> LiveSession -> ReviewController with 0 network calls."""
        root = self.tmp / "offline-root"
        vocab_bytes = json.dumps({"2": "alpha", "3": "beta"}).encode("utf-8")
        src = _write_model_dir(self.tmp / "offline-src", {"vocab.json": vocab_bytes})

        def forbid_network(*args: object, **kwargs: object) -> None:
            raise AssertionError("Network access is forbidden in offline runtime")

        class OfflineDiskEngine:
            info = EngineInfo("offline-standin")

            def __init__(self, model_dir: Path) -> None:
                self._vocab = json.loads((model_dir / "vocab.json").read_text(encoding="utf-8"))

            def run(self, request: object) -> Recognition:
                pcm = getattr(request, "pcm")
                words = [self._vocab[str(v)] for v in array("h", pcm) if str(v) in self._vocab]
                return Recognition(join_transcript(words))

            def close(self) -> None:
                pass

        class ToneVad:
            frame_samples = 512

            def probability(self, frame: bytes) -> float:
                return 1.0 if any(frame) else 0.0

            def reset(self) -> None:
                pass

        with (
            patch.object(socket, "socket", side_effect=forbid_network),
            patch.object(socket, "create_connection", side_effect=forbid_network),
            patch.object(socket, "getaddrinfo", side_effect=forbid_network),
        ):
            manifest = create_manifest(
                src,
                id="offline-asr",
                revision="v1",
                engine="offline-standin",
                format="json-vocab",
                license="MIT",
                min_memory_mb=64,
            )
            activate_model(root, src, manifest)
            readiness = model_readiness(root, "offline-asr", deep=True)
            self.assertEqual(readiness.state, "ready")
            self.assertTrue(readiness.hash_verified)
            verified_dir = model_path(root, "offline-asr", deep=True)

            events: list[object] = []
            got_partial = threading.Event()

            def on_event(ev: object) -> None:
                events.append(ev)
                if isinstance(ev, Partial):
                    got_partial.set()

            opts = LiveOptions(
                partials=True,
                first_partial_ms=64,
                partial_interval_ms=64,
                speculate_ms=64,
                endpoint_ms=128,
                max_utterance_s=2,
            )
            with LiveSession(
                lambda: OfflineDiskEngine(verified_dir),
                vad=ToneVad(),
                options=opts,
                on_event=on_event,
            ) as session:
                # Voiced frames containing tokens 2 and 3; wait for Partial before feeding silence
                speech = array("h", [1] * 512)
                speech[10] = 2
                speech[200] = 3
                session.feed(speech.tobytes())
                pad_voiced = array("h", [1] * 512).tobytes()
                for _ in range(4):
                    session.feed(pad_voiced)
                self.assertTrue(got_partial.wait(timeout=5.0))
                session.feed(bytes(512 * 2 * 10))
                report = session.finish()

            self.assertEqual(report.state, "completed")
            partials = [e for e in events if isinstance(e, Partial)]
            speech_commits = [e for e in events if isinstance(e, Commit) and e.kind == "speech"]
            self.assertGreaterEqual(len(partials), 1)
            self.assertEqual(len(speech_commits), 1)
            self.assertEqual(speech_commits[0].text, "alpha beta")

            # Run ReviewController completely offline
            snapshots: list[object] = []
            reviewer = glossary_reviewer([ReviewTerm("alpha beta", "AlphaBeta", "term")])
            controller = ReviewController(reviewer, on_change=snapshots.append)
            try:
                controller.commit("0", speech_commits[0].text)
                self.assertTrue(controller.wait(timeout=5.0))
                final_snap = controller.snapshot("0")
                self.assertEqual(final_snap.state, "reviewed")
                self.assertEqual(final_snap.display_text, "AlphaBeta")
                self.assertEqual(final_snap.raw_text, "alpha beta")
            finally:
                controller.close()

    def test_full_offline_flow_under_unshare_network_namespace(self) -> None:
        """F1 & F5: run full offline stack inside Linux unshare -rn (zero network interfaces)."""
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
            self.skipTest(f"unshare -rn unavailable in this environment: {probe.stderr.strip()}")

        script = f"""
from array import array
import errno, json, socket, sys, tempfile, threading
from pathlib import Path

sys.path.insert(0, {str(REPO_ROOT)!r})
from local_voice_runtime.contracts import Commit, EngineInfo, LiveOptions, Partial, Recognition, join_transcript
from local_voice_runtime.live import LiveSession
from local_voice_runtime.models import activate_model, create_manifest, model_path, model_readiness
from local_voice_runtime.review import ReviewController, ReviewTerm, glossary_reviewer

# Prove network is truly blocked inside unshare -rn
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try:
    try:
        s.connect(("1.1.1.1", 53))
        raise AssertionError("Expected network to be unreachable inside unshare -rn")
    except OSError as err:
        assert err.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EACCES, errno.EPERM), err
finally:
    s.close()

with tempfile.TemporaryDirectory() as td:
    tmp = Path(td)
    src = tmp / "src"
    src.mkdir()
    (src / "vocab.json").write_bytes(json.dumps({{"2": "alpha", "3": "beta"}}).encode("utf-8"))
    root = tmp / "store"

    m = create_manifest(src, id="netns-asr", revision="v1", engine="offline", format="json-vocab", license="MIT", min_memory_mb=64)
    activate_model(root, src, m)
    st = model_readiness(root, "netns-asr", deep=True)
    assert st.state == "ready" and st.hash_verified is True
    mdir = model_path(root, "netns-asr", deep=True)

    class StandIn:
        info = EngineInfo("offline")
        def __init__(self, p):
            self.v = json.loads((p / "vocab.json").read_text(encoding="utf-8"))
        def run(self, req):
            words = [self.v[str(x)] for x in array("h", req.pcm) if str(x) in self.v]
            return Recognition(join_transcript(words))
        def close(self):
            pass

    class Vad:
        frame_samples = 512
        def probability(self, frame): return 1.0 if any(frame) else 0.0
        def reset(self): pass

    events = []
    got_partial = threading.Event()
    def on_ev(ev):
        events.append(ev)
        if isinstance(ev, Partial):
            got_partial.set()
    opts = LiveOptions(partials=True, first_partial_ms=64, partial_interval_ms=64, speculate_ms=64, endpoint_ms=128)
    with LiveSession(lambda: StandIn(mdir), vad=Vad(), options=opts, on_event=on_ev) as sess:
        pcm = array("h", [1] * 512)
        pcm[5] = 2
        pcm[50] = 3
        sess.feed(pcm.tobytes())
        voiced = array("h", [1] * 512).tobytes()
        for _ in range(4):
            sess.feed(voiced)
        assert got_partial.wait(timeout=5.0), "expected offline partial"
        sess.feed(bytes(512 * 2 * 10))
        rep = sess.finish()
    assert rep.state == "completed"
    partials = [e for e in events if isinstance(e, Partial)]
    assert len(partials) >= 1
    commits = [e for e in events if isinstance(e, Commit) and e.kind == "speech"]
    assert len(commits) == 1 and commits[0].text == "alpha beta"

    ctrl = ReviewController(glossary_reviewer([ReviewTerm("alpha beta", "AlphaBeta", "term")]))
    try:
        ctrl.commit("0", commits[0].text)
        assert ctrl.wait(timeout=5.0)
        snap = ctrl.snapshot("0")
        assert snap.state == "reviewed" and snap.display_text == "AlphaBeta"
    finally:
        ctrl.close()

print("UNSHARE_OFFLINE_OK")
"""
        proc = subprocess.run(
            ["unshare", "-rn", sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "UNSHARE_OFFLINE_OK")


if __name__ == "__main__":
    unittest.main()
