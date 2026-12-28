# Third-party notices

This repository's code is under the [MIT License](LICENSE). It includes none of the packages and models below: you install or download them, and their licenses apply to your use.

## Installed by default

| Package | License | Use |
| --- | --- | --- |
| [PocketSphinx](https://github.com/cmusphinx/pocketsphinx) and its US English model | BSD style | Default engine of `local-voice` |
| [sounddevice](https://github.com/spatialaudio/python-sounddevice), cffi, pycparser | MIT, MIT-0, BSD-3-Clause | Dependencies of PocketSphinx. This project does not import them |

## Optional

| Package or model | License | Extra or command |
| --- | --- | --- |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper), CTranslate2 | MIT | `whisper`, `mlx` |
| onnxruntime, tokenizers, PyAV, NumPy, huggingface_hub | MIT, Apache-2.0, BSD-3-Clause, BSD-3-Clause and others, Apache-2.0 | Dependencies of faster-whisper |
| [Silero VAD](https://github.com/snakers4/silero-vad) v6 | MIT | A file inside the faster-whisper package |
| [mlx-audio](https://github.com/Blaizzy/mlx-audio), MLX | MIT | `mlx` |
| Whisper models, converted by Systran | MIT | `hf download Systran/faster-whisper-small` |
| [Qwen3-ASR](https://huggingface.co/Qwen/Qwen3-ASR-0.6B) 0.6B and 1.7B, 8-bit conversions | Apache-2.0 | `hf download mlx-community/Qwen3-ASR-0.6B-8bit` |

PyAV packages can contain FFmpeg libraries under the LGPL. Read their notices before you ship an application that includes them.

## Included in the site only

| Asset | License |
| --- | --- |
| Fragment Mono | SIL Open Font License 1.1, [text](site/fonts/OFL-FragmentMono.txt) |
| Instrument Sans | SIL Open Font License 1.1, [text](site/fonts/OFL-InstrumentSans.txt) |

The npm package contains no third-party code. Development uses TypeScript (Apache-2.0).
