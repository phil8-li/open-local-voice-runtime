"""1x file-backed PocketSphinx dictation; no microphone, network or text output.

Run `python bench_realtime.py corpus/en-300.wav > realtime.json`. Requires the
matching synthetic JSON manifest and sibling clips.json with its English WAVs.
Two independent continuous streams, synchronous segment decoding and a separate
series of short utterances run concurrently in different processes.
One stop per long stream is an observation, *not* a percentile.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from hashlib import sha256
from importlib.metadata import version
import json
from math import ceil
from pathlib import Path
from time import perf_counter, sleep
import wave
import weakref

from pocketsphinx import Decoder

from bench_wer_cer import word_error_rate
from local_voice import (
    DecodeSession, LongAudioSession, PocketSphinxRecognizer, SAMPLE_RATE, SAMPLE_WIDTH,
)

# Same opt-in first-pass search as PocketSphinxRecognizer(fast=True). Use
# kwargs to time a single model load for our instrumented Decoder subclass.
FAST_SEARCH = dict(fwdflat=False, bestpath=False, maxhmmpf=500, maxwpf=5)


def distribution(seconds):
    """Nearest-rank ms; don't estimate a tail from a handful of samples."""
    values = sorted(s * 1000 for s in seconds if s is not None)
    result = {"n": len(values)}
    if values:
        result["max"] = values[-1]
    if len(values) >= 20:
        result["p95"] = values[ceil(.95 * len(values)) - 1]
    return result


def load_fixture(path):
    meta = json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))
    with wave.open(str(path)) as source:
        length = source.getnframes()
        if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (
                1, SAMPLE_WIDTH, SAMPLE_RATE):
            raise ValueError('Expected mono 16 kHz PCM16')
        digest = sha256()
        while chunk := source.readframes(SAMPLE_RATE):
            digest.update(chunk)
    intervals = sorted((u['start_sample'], u['end_sample']) for u in meta['utterances'])
    if (digest.hexdigest() != meta['pcm_sha256'] or meta['sample_rate'] != SAMPLE_RATE
            or meta['duration_seconds'] * SAMPLE_RATE != length or not intervals
            or any(not 0 <= a < b <= length for a, b in intervals)):
        raise ValueError('WAV and speech manifest do not match')
    return length, intervals, digest.hexdigest()


class Probe(Decoder):
    """Observe changed partials before end_utt. Word ends are inclusive frames."""
    def start_utt(self):
        super().start_utt()
        self.previous = ''
        self.changes = 0
        self.first = self.word_end = None
        self.ends = 0

    def process_raw(self, data, no_search, full_utt):
        super().process_raw(data, no_search, full_utt)
        hypothesis = self.hyp()
        text = hypothesis.hypstr.strip() if hypothesis else ''
        if text == self.previous:
            return
        self.previous = text
        self.word_end = None
        if text:
            if self.first is None:
                self.first = perf_counter()
            self.changes += 1
            for token in self.seg() or ():
                if not token.word.startswith(('<', '[')):
                    self.word_end = (token.end_frame + 1) / self.config['frate']

    def end_utt(self):
        super().end_utt()
        self.ends += 1


def paced_frames(source, origin, start, stop, frame_ms):
    size = SAMPLE_RATE * frame_ms // 1000
    for pos in range(start, stop, size):
        end = min(pos + size, stop)
        frame = source.readframes(end - pos)
        # Only expose audio once the entire frame would have been captured.
        deadline = origin + (end - start) / SAMPLE_RATE
        wait = deadline - perf_counter()
        if wait > 0:
            sleep(wait)
        yield pos, end, frame, deadline


def play(source, decoder, start, stop, intervals, frame_ms, reference=None):
    source.setpos(start)
    late, lag, processing = [], [], []
    service = 0.0
    first_speech = (intervals[0][0] - start) / SAMPLE_RATE
    duration = (stop - start) / SAMPLE_RATE
    index = 0
    with DecodeSession(decoder) as session:
        origin = perf_counter()
        for pos, end, frame, deadline in paced_frames(source, origin, start, stop, frame_ms):
            offered = perf_counter()
            late.append(offered - deadline)
            if not session.feed(frame):
                raise RuntimeError('Frame rejected')
            session.drain()
            now = perf_counter()
            service += now - offered
            processing.append(now - deadline)
            while index < len(intervals) and intervals[index][1] <= pos:
                index += 1
            if index < len(intervals) and intervals[index][0] < end:
                # Sample every speech frame, including unchanged/stalled text.
                # Do not credit re-timing an unchanged partial as new output.
                frontier = decoder.word_end if decoder.word_end is not None else first_speech
                lag.append(now - origin - frontier)
        finish_start = perf_counter()
        final = session.finish()
        done = perf_counter()
    if (session.bytes_processed != (stop - start) * SAMPLE_WIDTH or decoder.ends != 1
            or session.outcome.status != 'completed'):
        raise RuntimeError('Incomplete stream')
    first = None if decoder.first is None else decoder.first - origin
    service += done - finish_start
    return {
        'whole_wer': None if reference is None else asdict(word_error_rate(reference, final)),
        'paced_input_frames_per_s': len(late) / (done - origin),
        'service_s': service, 'service_input_frames_per_s': len(late) / service,
        'frame_ms': frame_ms, 'audio_s': duration, 'wall_s': done - origin,
        'session': session.stats(), 'partial_changes': decoder.changes,
        'first_partial_from_start_ms': None if first is None else first * 1000,
        'first_partial_from_clip_ms': None if first is None else (first - first_speech) * 1000,
        'feed_lateness_ms': distribution(late),
        'frame_deadline_to_drain_ms': distribution(processing),
        'speech_to_partial_lag_ms': distribution(lag),
        'finish_call_ms': (done - finish_start) * 1000,
        'stop_to_final_ms': (done - origin - duration) * 1000,
        'final_words': len(final.split()),
    }


def stream(path, frame_ms, options):
    length, intervals, digest = load_fixture(path)
    meta = json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))
    reference = ' '.join(row['text'] for row in meta['utterances'])
    start = perf_counter()
    decoder = Probe(samprate=SAMPLE_RATE, **options)
    load = perf_counter() - start
    with wave.open(str(path)) as source:
        result = play(source, decoder, 0, length, intervals, frame_ms, reference)
    return dict(result, pcm_sha256=digest, model_load_ms=load * 1000)


def segmented(path, fast):
    """Contrast synchronous segment finals with streaming partials.

    The WAV can retain backlog while feed blocks, unlike a live input device.
    """
    length, _, _ = load_fixture(path)
    commits, late = [], []

    def commit(segment):
        commits.append((perf_counter() - origin, segment.end_sample / SAMPLE_RATE))

    with wave.open(str(path)) as source:
        session = LongAudioSession(PocketSphinxRecognizer(fast=fast), on_segment=commit,
                                   collect_text=False, segment_seconds=30)
        origin = perf_counter()
        for _, _, frame, deadline in paced_frames(source, origin, 0, length, 100):
            late.append(perf_counter() - deadline)
            if session.feed(frame) != len(frame):
                raise RuntimeError('Short segment feed')
        final = session.finish()
        wall = perf_counter() - origin
    if final.state != 'completed' or final.confirmed_range.end_sample != length or final.gaps:
        raise RuntimeError('Incomplete segmented stream')
    return {
        'mode': 'Synchronous block recognition; no partials; WAV retains backlog',
        'frame_ms': 100, 'segment_seconds': 30, 'wall_s': wall,
        'feed_lateness_ms': distribution(late), 'first_commit_ms': commits[0][0] * 1000,
        'segment_end_to_commit_ms': [(when - end) * 1000 for when, end in commits],
        'confirmed_samples': final.confirmed_range.end_sample,
        'stop_to_final_ms': (wall - length / SAMPLE_RATE) * 1000,
    }


def short_sessions(path, options):
    manifest = json.loads(path.with_name('clips.json').read_text(encoding='utf-8'))
    decoder = Probe(samprate=SAMPLE_RATE, **options)
    rows = []
    for clip in manifest['utterances']:
        if clip['lang'] != 'en':
            continue
        wav = (path.parent / clip['wav']).resolve()
        if not wav.is_relative_to(path.parent.resolve()):
            raise ValueError('Clip outside fixture directory')
        with wave.open(str(wav)) as source:
            end = source.getnframes()
            if (source.getnchannels(), source.getsampwidth(), source.getframerate(), end) != (
                    1, SAMPLE_WIDTH, SAMPLE_RATE, clip['end_sample']):
                raise ValueError('Expected annotated mono 16 kHz PCM16')
            rows.append(play(source, decoder, 0, end, [(0, end)], 20))
    return {
        'sessions': len(rows), 'frame_ms': 20,
        'audio_s': sum(row['audio_s'] for row in rows),
        'wall_s': sum(row['wall_s'] for row in rows),
        'first_partial_ms': distribution(row['first_partial_from_start_ms'] / 1000
                                         for row in rows if row['partial_changes']),
        'stop_to_final_ms': distribution(row['stop_to_final_ms'] / 1000 for row in rows),
        'without_partial': sum(not row['partial_changes'] for row in rows),
        'without_final_words': sum(not row['final_words'] for row in rows),
    }


def cancellations(path, options):
    _, intervals, _ = load_fixture(path)
    for i in range(100):
        releases, terminals = [], []
        with path.open('rb') as track, wave.open(track) as source:
            def release():
                releases.append(True)
                track.close()

            decoder = Probe(samprate=SAMPLE_RATE, **options)
            ref = weakref.ref(decoder)
            source.setpos(intervals[i % len(intervals)][0])
            with DecodeSession(decoder, on_release=release, on_terminal=terminals.append) as session:
                if not session.feed(source.readframes(1600)):
                    raise RuntimeError('Frame rejected')
                session.drain()
                if not session.feed(source.readframes(320)):
                    raise RuntimeError('Pending frame rejected')
                outcome = session.cancel()
                session.cancel()
                if (not track.closed or releases != [True] or terminals != [outcome]
                        or outcome.status != 'cancelled' or decoder.ends != 1
                        or session.buffered_bytes or session.buffered_chunks
                        or session.bytes_processed != 1600 * SAMPLE_WIDTH):
                    raise RuntimeError(f'Incomplete teardown at cycle {i}')
            del decoder
            if ref() is not None:
                raise RuntimeError('Decoder retained after cancellation')
    return {'cycles': 100, 'active_wav_tracks': 0, 'retained_decoders': 0,
            'buffered_bytes': 0, 'paced': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('wav', type=Path)
    parser.add_argument('--fast', action='store_true',
                        help='Opt into first-pass search; may reduce recognition accuracy')
    args = parser.parse_args()
    options = FAST_SEARCH if args.fast else {}
    with ProcessPoolExecutor(max_workers=5) as pool:
        streams = [pool.submit(stream, args.wav, ms, options) for ms in (20, 100)]
        segments = pool.submit(segmented, args.wav, args.fast)
        short = pool.submit(short_sessions, args.wav, options)
        cancel = pool.submit(cancellations, args.wav, options)
        report = {
            'pocketsphinx': version('pocketsphinx'), 'search_overrides': options,
            'method': '1x paced WAV, warm DecodeSession, not microphone capture; separate processes',
            'lag': 'Wall time after draining each speech frame minus latest changed partial lexical end; '
                   'before any visible words, age since first annotated clip start. Includes stalls after pauses.',
            'stop': 'Scheduled last sample to finish return, including backlog and final frame processing.',
            'fps': 'Input chunks per second; service includes feed/drain, partial observation and finish '
                   'but excludes intentional pacing, model load and scoring.',
            'continuous': [job.result() for job in streams],
            'short_utterances_only': short.result(),
            'segmented_not_streaming': segments.result(),
            'cancel': cancel.result(),
        }
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
