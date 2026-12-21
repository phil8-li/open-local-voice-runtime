"""Offline transcription. One fresh decoder per utterance."""
import argparse
import json
import wave
from pathlib import Path
from typing import Iterator, Protocol


class Hypothesis(Protocol):
    hypstr: str


class Recognizer(Protocol):
    def start_utt(self) -> None: ...
    def process_raw(self, data: bytes, no_search: bool, full_utt: bool) -> None: ...
    def end_utt(self) -> None: ...
    def hyp(self) -> Hypothesis | None: ...


def decode(chunks: Iterator[bytes], recognizer: Recognizer) -> str:
    recognizer.start_utt()
    try:
        for chunk in chunks:
            if len(chunk) % 2:
                raise ValueError("Expected complete 16-bit PCM samples")
            if chunk:
                recognizer.process_raw(chunk, False, False)
    finally:
        recognizer.end_utt()
    result = recognizer.hyp()
    return result.hypstr if result else ""


def transcribe(path: str | Path, recognizer: Recognizer | None = None) -> str:
    with wave.open(str(path), "rb") as audio:
        if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 16000):
            raise ValueError("Expected mono 16 kHz signed 16-bit PCM WAV")
        if not 0 < audio.getnframes() <= 16000 * 300:
            raise ValueError("Expected a non-empty clip up to five minutes")
        if recognizer is None:
            from pocketsphinx import Decoder
            recognizer = Decoder(samprate=16000)

        # The WAV size is bounded. Full-utterance normalization improves
        # recognition of short recordings compared with incremental decoding.
        frames = audio.getnframes()
        data = audio.readframes(frames)
        if len(data) != frames * 2:
            raise ValueError("Truncated recording")
        recognizer.start_utt()
        try:
            recognizer.process_raw(data, False, True)
        finally:
            recognizer.end_utt()
        result = recognizer.hyp()
        return result.hypstr if result else ""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps({"text": transcribe(args.wav)}, ensure_ascii=False))
    except (ValueError, OSError, EOFError, wave.Error) as error:
        parser.error(str(error) or "Invalid WAV")


if __name__ == "__main__":
    main()
