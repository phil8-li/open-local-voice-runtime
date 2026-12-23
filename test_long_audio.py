"""Deterministic transport tests. No speech model or synthetic accuracy claims."""
import json
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from local_voice import (
    AudioSegmenter, FasterWhisperRecognizer, InvalidAudioError, LongAudioSession,
    SAMPLE_RATE, SampleRange, TimedWord, iter_wav_pcm, main, transcribe, transcribe_long_audio,
)

SECOND = b'\x80\x11' * SAMPLE_RATE


class Fixture:
    """Fake timestamped recognizer which cannot accept more than five seconds."""

    def __init__(self, fail_at=None, error=TimeoutError):
        self.calls = []
        self.fail_at = fail_at
        self.error = error

    def recognize(self, pcm, *, initial_prompt):
        self.calls.append((len(pcm), initial_prompt))
        if len(pcm) > 5 * len(SECOND):
            raise ValueError('short limit exceeded')
        if len(self.calls) == self.fail_at:
            raise self.error('private error detail')
        end = len(pcm) // 2
        return [TimedWord(end - 1, end, ' check')]


class AudioTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'synthetic.wav'

    def write(self, data, rate=SAMPLE_RATE, channels=1):
        with wave.open(str(self.path), 'wb') as output:
            output.setparams((channels, 2, rate, 0, 'NONE', ''))
            output.writeframes(data)

    def test_short_cap_rotates_without_pause_or_loss_at_boundaries(self):
        for seconds in (119, 120, 121, 299, 300, 301):
            with self.subTest(seconds=seconds):
                self.write(SECOND * seconds)
                engine = Fixture()
                commits = []
                result = transcribe_long_audio(self.path, engine, segment_seconds=5,
                                               on_segment=commits.append, collect_text=False)
                self.assertEqual(result.state, 'completed')
                self.assertEqual(result.text, '')
                self.assertEqual(result.input_range, SampleRange(0, SAMPLE_RATE * seconds))
                self.assertEqual(result.input_range, result.confirmed_range)
                self.assertEqual(result.gaps, ())
                self.assertEqual(len(commits), result.segment_index)
                cursor = 0
                for index, segment in enumerate(commits):
                    self.assertEqual((segment.segment_index, segment.start_sample), (index, cursor))
                    self.assertEqual(segment.end_sample, min(SAMPLE_RATE * seconds,
                                                             SAMPLE_RATE * (5 + 4 * index)))
                    self.assertEqual(segment.text, 'check')
                    cursor = segment.end_sample
                self.assertEqual(cursor, SAMPLE_RATE * seconds)
        with self.assertRaises(InvalidAudioError):
            transcribe(self.path, object())  # The original short-clip guard still applies.

    def test_progressive_reader_validates_trailing_chunks_before_first_yield(self):
        self.write(SECOND * 6)
        blocks = list(iter_wav_pcm(self.path, chunk_frames=317))
        self.assertEqual(b''.join(blocks), SECOND * 6)
        self.assertLessEqual(max(map(len, blocks)), 634)
        data = bytearray(self.path.read_bytes()) + b'data\x02\0\0\0xx'
        struct.pack_into('<I', data, 4, len(data) - 8)
        self.path.write_bytes(data)
        with self.assertRaises(InvalidAudioError):
            next(iter_wav_pcm(self.path))
        with patch('local_voice.PocketSphinxRecognizer') as factory:
            with self.assertRaises(InvalidAudioError):
                transcribe_long_audio(self.path)
            factory.assert_not_called()

    def test_linear_phase_and_stereo_mix_across_blocks(self):
        self.write(struct.pack('<hhhhhh', 0, 2, 4, 6, 8, 10), 8000, 2)
        with self.assertRaises(InvalidAudioError):
            next(iter_wav_pcm(self.path))
        for chunk in (1, 2, 10):
            blocks = list(iter_wav_pcm(self.path, chunk_frames=chunk, resample=True))
            self.assertEqual(struct.unpack('<6h', b''.join(blocks)), (1, 3, 5, 7, 9, 9))
            self.assertLessEqual(max(map(len, blocks)), chunk * 2)
        self.write(SECOND * 3, 44100)
        one = b''.join(iter_wav_pcm(self.path, chunk_frames=1, resample=True))
        self.assertEqual(one, b''.join(iter_wav_pcm(self.path, resample=True)))
        result = transcribe_long_audio(self.path, Fixture(), resample=True)
        self.assertEqual(result.confirmed_range.end_sample * 2, len(one))
        self.assertEqual(result.state, 'completed')

    def test_cli_failure_never_publishes_half_text_as_success(self):
        self.write(SECOND * 6)
        args = [str(self.path), '--long', '--segment-seconds', '5', '--json']
        with patch('local_voice.PocketSphinxRecognizer', return_value=Fixture(2, PermissionError)), \
                patch('builtins.print') as emit, patch('sys.stderr'), self.assertRaises(SystemExit) as exit_code:
            main(args)
        self.assertEqual(exit_code.exception.code, 2)
        report = json.loads(emit.call_args.args[0])
        self.assertEqual((report['state'], report['text']), ('failed', 'check'))
        self.assertEqual(report['gaps'][0]['end_sample'], 96000)

    def test_optional_whisper_never_attempts_tokenizer_fallback(self):
        calls = []

        def cached(name, **options):
            self.assertEqual(options, {'local_files_only': True})
            return self.path.parent

        def model(path, **options):
            calls.append((path, options))

        with patch.dict(sys.modules, {
            'faster_whisper': SimpleNamespace(WhisperModel=model),
            'faster_whisper.utils': SimpleNamespace(download_model=cached),
        }):
            with self.assertRaises(FileNotFoundError):
                FasterWhisperRecognizer()
            self.assertFalse(calls)
            (self.path.parent / 'tokenizer.json').write_text('{}')
            recognizer = FasterWhisperRecognizer(language='zh')
            self.assertFalse(recognizer.use_prompt)
            self.assertTrue(calls[0][1]['local_files_only'])

    def test_limits(self):
        for limit, overlap in ((0, 0), (301, 0), (1, 1), (5, -1), (True, 0), (float('nan'), 0)):
            with self.assertRaises(ValueError):
                AudioSegmenter(limit, overlap)

    def test_auth_expiry_preserves_prefix_and_entire_unread_tail(self):
        self.write(SECOND * 31)
        result = transcribe_long_audio(self.path, Fixture(2, PermissionError), segment_seconds=5)
        self.assertEqual(result.state, 'failed')
        self.assertEqual(result.text, 'check')
        self.assertEqual(result.retry_from_sample, 80000)
        self.assertEqual(result.pending_tail_range, SampleRange(80000, 496000))
        gap, = result.gaps
        self.assertEqual((gap.start_sample, gap.end_sample, gap.reason), (80000, 496000, 'PermissionError'))
        self.assertIn('replay', gap.retry_hint)
        self.assertNotIn('private', str(result))

    def test_oversized_feed_timeout_and_resend_only_unconsumed_suffix(self):
        engine = Fixture(2)
        session = LongAudioSession(engine, segment_seconds=5)
        pcm = SECOND * 12
        used = session.feed(pcm)
        self.assertEqual(used, 9 * len(SECOND))
        self.assertEqual(session.finish().state, 'recoverable')
        self.assertEqual(session.resume().confirmed_range.end_sample, 9 * SAMPLE_RATE)
        self.assertEqual(session.finish().reason, 'missing-input')
        session.resume()
        self.assertEqual(session.feed(pcm[used:]), len(pcm) - used)
        result = session.finish()
        self.assertEqual(result.text, 'check check check')
        self.assertEqual(result.confirmed_range.end_sample, 12 * SAMPLE_RATE)
        self.assertEqual(result.state, 'completed')
        self.assertEqual(session.finish(), result)
        self.assertEqual(len(engine.calls), 4)

    def test_disconnect_host_replays_short_and_thirty_second_backlog(self):
        for duration in (1, 30):
            session = LongAudioSession(Fixture(), segment_seconds=5)
            session.feed(SECOND * 5)
            paused = session.interrupt('offline')
            self.assertEqual(paused.retry_from_sample, 80000)
            self.assertEqual(session.feed(SECOND), 0)
            self.assertEqual(session.finish().state, 'recoverable')
            session.resume()
            session.feed(SECOND * duration)
            result = session.finish()
            self.assertEqual(result.state, 'completed')
            self.assertEqual(result.confirmed_range.end_sample, (5 + duration) * SAMPLE_RATE)
            self.assertFalse(result.gaps)

    def test_bad_buffers_and_media_errors_never_finalize_a_prefix(self):
        session = LongAudioSession(Fixture(), segment_seconds=5)
        session.feed(SECOND * 5)
        with self.assertRaises(InvalidAudioError):
            session.feed('invalid')
        self.assertEqual(session.finish().state, 'failed')
        self.write(SECOND * 7)

        def interrupted(*args):
            yield SECOND * 5
            raise OSError('unavailable')

        with patch('local_voice._pcm_blocks', interrupted):
            result = transcribe_long_audio(self.path, Fixture(), segment_seconds=5)
        self.assertEqual(result.state, 'failed')
        self.assertEqual(result.text, 'check')
        self.assertEqual(result.pending_tail_range, SampleRange(80000, 112000))

    def test_paused_producer_must_replay_rejected_bytes(self):
        session = LongAudioSession(Fixture(), segment_seconds=5)
        session.feed(SECOND * 5)
        session.interrupt('offline')
        self.assertEqual(session.feed(SECOND), 0)
        self.assertEqual(session.progress().gaps[0].end_sample, 96000)
        session.resume()
        self.assertEqual(session.finish().reason, 'missing-input')
        session.resume()
        session.feed(SECOND)
        self.assertEqual(session.finish().confirmed_range, SampleRange(0, 96000))

    def test_natural_pause_silence_and_last_sample(self):
        commits = []
        engine = Fixture()
        session = LongAudioSession(engine, segment_seconds=5, on_segment=commits.append)
        session.feed(SECOND * 4 + bytes(len(SECOND) * 39))
        self.assertLess(commits[0].end_sample, 5 * SAMPLE_RATE)
        self.assertEqual(len(engine.calls), 1)  # old overlap must not trigger hallucinations
        self.assertEqual(session.feed(b'\x01'), 1)
        self.assertEqual(session.feed(b'\x10'), 1)
        result = session.finish()
        self.assertEqual(result.text, 'check check')
        self.assertEqual(result.confirmed_range.end_sample, 43 * SAMPLE_RATE + 1)
        self.assertEqual(result.pending_tail_range.start_sample, result.input_range.end_sample)
        self.assertEqual(len(engine.calls), 2)

    def test_reordered_timed_finals_and_identity_not_lexical_deduplication(self):
        class Engine:
            def recognize(self, pcm, *, initial_prompt):
                if not initial_prompt:
                    return [TimedWord(75000, 77900, ' check', 'a')]
                return [TimedWord(19000, 20000, ' 确认', 'c'),
                        TimedWord(14000, 16100, ' check', 'a'),  # jitter, same occurrence
                        TimedWord(1, 15900, ' old'),  # context only, no event ID
                        TimedWord(16100, 17000, ' check', 'b'),
                        TimedWord(20000, 21000, '确认', 'd')]
        session = LongAudioSession(Engine(), segment_seconds=5)
        session.feed(SECOND * 6)
        self.assertEqual(session.finish().text, 'check check 确认确认')

    def test_tail_failure_cancel_and_interrupted_decoder_cannot_complete(self):
        session = LongAudioSession(Fixture(1), segment_seconds=5)
        session.feed(SECOND)
        self.assertEqual(session.finish().state, 'recoverable')
        session.resume()
        self.assertEqual(session.finish().text, 'check')
        session.close()
        self.assertEqual(session.progress().text, '')
        session = LongAudioSession(Fixture(), segment_seconds=5)
        session.feed(b'x')
        self.assertEqual(session.finish().state, 'failed')
        session = LongAudioSession(Fixture(1, KeyboardInterrupt), segment_seconds=5)
        session.feed(SECOND)
        with self.assertRaises(KeyboardInterrupt):
            session.finish()
        self.assertEqual(session.finish().state, 'failed')

    def test_reentrant_sink_pause_does_not_duplicate_any_delivered_commit(self):
        for duration in (1, 5):
            with self.subTest(duration=duration):
                delivered = []
                paused = []

                def sink(segment):
                    delivered.append((segment.segment_index, segment.start_sample, segment.end_sample))
                    if len(delivered) == 1:
                        paused.append(session.interrupt('disconnected'))

                session = LongAudioSession(Fixture(), segment_seconds=5, on_segment=sink)
                session.feed(SECOND * duration)
                self.assertEqual(session.finish().state, 'recoverable')
                session.resume()
                result = session.finish()
                self.assertEqual(delivered, [(0, 0, duration * SAMPLE_RATE)])
                self.assertEqual(paused[0].retry_from_sample, duration * SAMPLE_RATE)
                self.assertEqual((result.state, result.segment_index, result.text), ('completed', 1, 'check'))

    def test_sink_exception_invalidates_retry_even_if_sink_requested_pause(self):
        def sink(segment):
            if segment.segment_index == 1:
                session.interrupt('disconnected')
                raise RuntimeError('sink failed')

        session = LongAudioSession(Fixture(), segment_seconds=5, on_segment=sink)
        session.feed(SECOND * 6)
        with self.assertRaisesRegex(RuntimeError, 'sink failed'):
            session.finish()
        result = session.resume()
        self.assertEqual((result.state, result.segment_index, result.text), ('failed', 1, 'check'))
        self.assertEqual(result.pending_tail_range, SampleRange(80000, 96000))
        self.assertEqual(session.finish(), result)

    def test_cancel_inside_successful_sink_is_terminal_and_drops_text(self):
        delivered = []

        def sink(segment):
            delivered.append(segment.segment_index)
            session.cancel()

        session = LongAudioSession(Fixture(), segment_seconds=5, on_segment=sink)
        session.feed(SECOND * 6)
        self.assertEqual(session.resume().state, 'cancelled')
        result = session.finish()
        self.assertEqual(delivered, [0])
        self.assertEqual((result.state, result.text), ('cancelled', ''))
        self.assertFalse(session._pending or session._context or session._prompt)

    def test_reentrant_cancel_discards_late_words_and_sensitive_buffers(self):
        class Engine:
            def recognize(self, pcm, *, initial_prompt):
                session.cancel()
                return [TimedWord(0, 1, 'late')]
        session = LongAudioSession(Engine(), segment_seconds=5)
        session.feed(SECOND)
        result = session.finish()
        self.assertEqual((result.state, result.text, result.segment_index), ('cancelled', '', 0))
        self.assertFalse(session._pending or session._context or session._prompt)
        self.assertIsNone(session._recognizer)
        self.assertEqual(session.feed(SECOND), 0)
        self.assertEqual(session.finish(), result)


    def test_seam_fragment_500_random_tracks_and_oracle(self):
        import random
        from local_voice import _is_cjk, _join_transcript
        from local_voice_runtime.contracts import is_cjk, join_transcript

        # 1. Compare _is_cjk / _join_transcript with contracts across the entire BMP (0..0xFFFF)
        for cp in range(0x10000):
            ch = chr(cp)
            self.assertEqual(_is_cjk(ch), is_cjk(ch), f"BMP mismatch at U+{cp:04X}")
        for parts in (
            ["你好", "世界"],
            ["你好", "world"],
            ["hello", "世界"],
            ["안녕", "하세요"],
            ["東京", "タワー"],
            ["hello", "", "world"],
            ["", "你好", "", "吗"],
        ):
            self.assertEqual(_join_transcript(parts), join_transcript(parts))

        # 2. Verify D3 Mandarin join in LongAudioSession.progress().text
        class ZhEngine:
            def recognize(self, pcm, *, initial_prompt):
                end = len(pcm) // 2
                return [TimedWord(end - 2, end, "你好")]

        s_zh = LongAudioSession(ZhEngine(), segment_seconds=5)
        s_zh.feed(SECOND * 9)
        self.assertEqual(s_zh.finish().text, "你好你好")

        # 3. 500 random word tracks with forced cuts: 0 fragments, 0 lost words, exact tiling
        def make_indexed_pcm(total_samples):
            pairs = total_samples // 2
            vals = []
            for k in range(pairs):
                vals.append(0x2000 | ((k >> 12) & 0x0FFF))
                vals.append(0x1000 | (k & 0x0FFF))
            return struct.pack(f"<{len(vals)}h", *vals)

        def decode_origin(pcm):
            a, b, c = struct.unpack_from("<hhh", pcm, 0)
            if a & 0x2000:
                return (((a & 0x0FFF) << 12) | (b & 0x0FFF)) * 2
            return (((b & 0x0FFF) << 12) | (c & 0x0FFF)) * 2 - 1

        class TrackEngine:
            def __init__(self, track):
                self.track = track
                self.windows = []

            def recognize(self, pcm, *, initial_prompt):
                origin = decode_origin(pcm)
                end = origin + len(pcm) // 2
                self.windows.append((origin, end))
                out = []
                for ws, we, wtext in self.track:
                    a, b = max(ws, origin), min(we, end)
                    if b <= a:
                        continue
                    if b < we:
                        # Word cut at window right edge -> emit fragment if >= 40 ms audible
                        if b - a >= 640:
                            frag = " FRAG_" + wtext.strip()
                            out.append(TimedWord(a - origin, b - origin, frag))
                    else:
                        out.append(TimedWord(a - origin, b - origin, wtext))
                return out

        total_samples = 12 * SAMPLE_RATE
        indexed_pcm = make_indexed_pcm(total_samples)
        rng = random.Random(2026)

        for trial in range(500):
            track = []
            pos = rng.randint(1600, 4800)
            word_idx = 0
            while pos < total_samples - 8000:
                dur = rng.randint(2400, 7200)  # 150..450 ms
                # Force at least one word to straddle the 5 s cut (80000) in most trials
                if trial < 350 and pos < 80000 < pos + dur + 3200:
                    pos = rng.randint(80000 - dur + 800, 80000 - 800)
                if pos + dur >= total_samples:
                    break
                track.append((pos, pos + dur, f" w{word_idx}"))
                word_idx += 1
                pos += dur + rng.randint(800, 3200)

            expected_text = " ".join(w[2].strip() for w in track)
            commits = []
            engine = TrackEngine(track)
            session = LongAudioSession(engine, segment_seconds=5, overlap_seconds=1, on_segment=commits.append)
            session.feed(indexed_pcm)
            res = session.finish()

            self.assertEqual(res.state, "completed", f"trial={trial}")
            self.assertNotIn("FRAG_", res.text, f"seam fragment leaked in trial={trial}: {res.text}")
            self.assertEqual(res.text, expected_text, f"word lost or duplicated in trial={trial}")
            cursor = 0
            for idx, seg in enumerate(commits):
                self.assertEqual((seg.segment_index, seg.start_sample), (idx, cursor))
                self.assertGreater(seg.end_sample, seg.start_sample)
                cursor = seg.end_sample
            self.assertEqual(cursor, total_samples)
            # Verify _context of segment k+1 starts at seg[k].end_sample - overlap
            for k in range(len(commits) - 1):
                expected_win_start = max(0, commits[k].end_sample - SAMPLE_RATE)
                self.assertEqual(engine.windows[k + 1][0], expected_win_start)

        # 4. Oracle check: when no word ends within 20 ms of a forced cut, segment ranges match un-shortened cuts
        safe_track = [
            (10000, 14000, " alpha"),
            (50000, 54000, " beta"),
            (90000, 94000, " gamma"),
            (160000, 164000, " delta"),
        ]
        safe_commits = []
        s_safe = LongAudioSession(TrackEngine(safe_track), segment_seconds=5, overlap_seconds=1,
                                  on_segment=safe_commits.append)
        s_safe.feed(indexed_pcm)
        r_safe = s_safe.finish()
        self.assertEqual(r_safe.text, "alpha beta gamma delta")
        self.assertEqual(
            [(c.start_sample, c.end_sample) for c in safe_commits],
            [(0, 80000), (80000, 144000), (144000, 192000)],
        )


if __name__ == '__main__':
    unittest.main()
