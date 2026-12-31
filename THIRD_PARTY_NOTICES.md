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
| [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx), k2-fsa/icefall | Apache-2.0 | `sherpa` |
| onnxruntime, tokenizers, PyAV, NumPy, huggingface_hub | MIT, Apache-2.0, BSD-3-Clause, BSD-3-Clause and others, Apache-2.0 | Dependencies of faster-whisper / sherpa-onnx |
| [Silero VAD](https://github.com/snakers4/silero-vad) v6 | MIT | A file inside the faster-whisper package |
| [mlx-audio](https://github.com/Blaizzy/mlx-audio), MLX | MIT | `mlx` |
| Whisper models (`tiny`, `base`, `small`), converted by Systran | MIT | `hf download Systran/faster-whisper-base` |
| [Qwen3-ASR](https://huggingface.co/Qwen/Qwen3-ASR-0.6B) 0.6B and 1.7B, 8-bit conversions | Apache-2.0 | `hf download mlx-community/Qwen3-ASR-0.6B-8bit` |
| [Streaming Zipformer Bilingual zh-en](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20) (INT8, upstream `pfluo/k2fsa-zipformer-chinese-english-mixed`) | Apache-2.0 (code, weights, ONNX) | `hf download csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20` |
| [SenseVoice-Small](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17) (INT8, upstream `FunAudioLLM/SenseVoice`) | MIT + Apache-2.0 (code), FunASR Model License v1.1 (weights/ONNX, commercial use permitted with notice) | `hf download csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17` |
| [Streaming Paraformer Bilingual zh-en](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-paraformer-bilingual-zh-en) (INT8, upstream ModelScope DAMO Paraformer) | MIT + Apache-2.0 (code), FunASR Model License v1.1 (weights) | `hf download csukuangfj/sherpa-onnx-streaming-paraformer-bilingual-zh-en` |

PyAV packages can contain FFmpeg libraries under the LGPL. Read their notices before you ship an application that includes them.

## Phonetic lookup data

The zero-dependency Chinese phonetic similarity table in `local_voice_runtime/profile.py` and `src/profile.ts` maps GB2312 level-1 character code offsets (ordered alphabetically by Mandarin pinyin syllable in GB 2312-80) to their 396 syllable headings using standard runtime `gb2312` codecs, without embedding external corpora or third-party code.

## Included in the site only

| Asset | License |
| --- | --- |
| Fragment Mono | SIL Open Font License 1.1, [text](site/fonts/OFL-FragmentMono.txt) |
| Instrument Sans | SIL Open Font License 1.1, [text](site/fonts/OFL-InstrumentSans.txt) |

The npm package contains no third-party code. Development uses TypeScript (Apache-2.0).
