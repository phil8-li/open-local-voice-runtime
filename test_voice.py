import unittest
import wave
from tempfile import TemporaryDirectory
from pathlib import Path
from types import SimpleNamespace
from local_voice import decode, transcribe


class Fake:
    def start_utt(self):
        self.data = bytearray()
        self.ended = False

    def process_raw(self, data, no_search, full_utt):
        self.data.extend(data)

    def end_utt(self):
        self.ended = True

    def hyp(self):
        return SimpleNamespace(hypstr="hello") if self.data else None


class Tests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.wav = Path(folder.name) / "clip.wav"
        self.engine = Fake()

    def write(self, rate):
        with wave.open(str(self.wav), "wb") as audio:
            audio.setparams((1, 2, rate, 0, "NONE", ""))
            audio.writeframes(bytes(5000))

    def test_chunks(self):
        self.write(16000)
        self.assertEqual(transcribe(self.wav, self.engine), "hello")
        self.assertEqual(len(self.engine.data), 5000)
        self.assertTrue(self.engine.ended)

    def test_raw(self):
        self.assertEqual(decode(iter([b"ab", b"cd"]), self.engine), "hello")
        self.assertEqual(self.engine.data, b"abcd")

    def test_invalid_format(self):
        self.write(8000)
        with self.assertRaises(ValueError):
            transcribe(self.wav, self.engine)

    def test_truncated(self):
        self.write(16000)
        self.wav.write_bytes(self.wav.read_bytes()[:-4])
        with self.assertRaises(ValueError):
            transcribe(self.wav, self.engine)
        self.assertFalse(hasattr(self.engine, "ended"))

    def test_empty_and_odd(self):
        self.assertEqual(decode(iter([]), self.engine), "")
        with self.assertRaises(ValueError):
            decode(iter([b"x"]), self.engine)
        self.assertTrue(self.engine.ended)
