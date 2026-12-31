# Offline Model Manifests, Verification, and Atomic Activation

`local_voice_runtime.models` manages on-device speech model packages without making network calls or loading engine weights.

## Core guarantees

- **Zero network, zero silent fallback:** The host downloads files; the library verifies sizes, SHA-256 digests, platform, and minimum memory, then activates the package in one atomic step.
- **Readiness without loading:** `model_readiness(root, model_id, deep=False)` reports `"ready"`, `"missing"`, `"incomplete"`, `"corrupt"`, or `"incompatible"` along with `total_bytes`, `min_memory_mb`, `license`, `engine`, and `hash_verified` (`True` only when `deep=True` verified every SHA-256 digest and confirmed no unlisted files exist in the store directory).
- **Atomic activation:** `activate_model(root, source, manifest)` copies files into staging with `O_EXCL` and `O_NONBLOCK` (rejecting FIFOs/non-regular files), `fsync`s and re-reads every copy to verify its SHA-256, moves staging into `store/<model_id>/<manifest_sha256>/`, syncs the directory, and switches `active/<model_id>.json` with `os.replace`. Any error, `ENOSPC`, corrupt file, or process crash leaves the previously active model untouched.
- **Integrity boundary:** SHA-256 verification detects accidental corruption, partial downloads, and unlisted extra files (including `._*.safetensors`), assuming only the host writes to the model registry directory. It is not a cryptographic defense against a local attacker with write access to both the manifest and the pointer file.

## Python example

```python
import tempfile
from pathlib import Path
from local_voice_runtime import activate_model, create_manifest, model_path, model_readiness

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp) / "registry"
    src = Path(tmp) / "downloaded"
    src.mkdir()
    (src / "model.bin").write_bytes(b"offline-weights-v1")
    (src / "tokens.txt").write_text("a 0\n", encoding="utf-8")

    assert model_readiness(root, "compact-asr").state == "missing"
    manifest = create_manifest(
        src, id="compact-asr", revision="1.0", engine="sherpa-onnx",
        format="onnx-int8", license="Apache-2.0", min_memory_mb=420,
    )
    ready = activate_model(root, src, manifest)
    assert ready.state == "ready" and ready.hash_verified is True
    assert model_path(root, "compact-asr", deep=True).is_dir()
```
