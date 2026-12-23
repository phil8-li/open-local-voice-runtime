"""Offline ASR measurements for bench_corpus.py; never log words or audio.

Run each manifest in a fresh process for independent peak RSS. Long files use
actual session commits, not cached per-clip hypotheses. Timing excludes scoring
and the separate tail control. Rates are fractions; drift is percentage points.
The scoring host retains labels and hypotheses in RAM, not the session itself.
Use trusted, synthetic fixture manifests with non-sensitive speaker/noise labels.
No output includes references or hypotheses.

Example (cached model required):
  python bench_long_audio.py --backend faster-whisper corpus/tri-300.json
  python bench_long_audio.py --backend pocketsphinx --fast corpus/en-7200.json
  python bench_long_audio.py --backend faster-whisper --clips-language mixed corpus/clips.json

WER/CER/MER are micro-averaged per utterance. Times reported as start/middle/end
are thirds; seam±5s selects utterance midpoints near actual segment boundaries,
not nominal 30 s marks. Silence insertions count; words in overlapping speech
cannot be attributed to speakers reliably by timestamp alone. Entity recall
counts exactly matched labeled occurrences, not precision or semantic equality.
"""
from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import defaultdict
from dataclasses import asdict, dataclass
from importlib.metadata import version
import json
from pathlib import Path
from time import perf_counter
import wave

from bench_wer_cer import METRICS, _max_rss_kib, entity_hits, word_error_rate
import local_voice as voice

RATE = voice.SAMPLE_RATE


@dataclass
class Counts:
    utterances: int = 0
    reference_tokens: int = 0
    substitutions: int = 0
    deletions: int = 0
    insertions: int = 0
    names: int = 0
    correct_names: int = 0
    numbers: int = 0
    correct_numbers: int = 0

    def add(self, result, names, numbers):
        self.utterances += 1
        self.reference_tokens += result.reference_length
        self.substitutions += result.substitutions
        self.deletions += result.deletions
        self.insertions += result.insertions
        self.correct_names += names[0]
        self.names += names[1]
        self.correct_numbers += numbers[0]
        self.numbers += numbers[1]

    def report(self):
        edits = self.substitutions + self.deletions + self.insertions
        return {**asdict(self),
                'rate': edits / self.reference_tokens if self.reference_tokens else None,
                'proper_noun_recall': self.correct_names / self.names if self.names else None,
                'number_recall': self.correct_numbers / self.numbers if self.numbers else None}


def score(rows, hypotheses, samples=0, seams=()):
    """Micro-average per utterance; speaker/noise/position strata can overlap."""
    groups = defaultdict(Counts)
    for row, hyp in zip(rows, hypotheses, strict=True):
        label, metric = METRICS[row['lang']]
        result = metric(row['text'], hyp)
        names = entity_hits(row['proper_nouns'], hyp)
        numbers = entity_hits(row['numbers'], hyp)
        tags = ['all', 'speaker:' + row['speaker'], 'noise:' + row['noise']]
        if samples:
            center = (row['start_sample'] + row['end_sample']) // 2
            tags.append(('start', 'middle', 'end')[center * 3 // samples])
            tags.append('role:' + row['role'])
            index = bisect_right(seams, center + 5 * RATE)
            if index and seams[index - 1] >= center - 5 * RATE:
                tags.append('seam±5s')
        for tag in tags:
            groups[f'{label}/{tag}'].add(result, names, numbers)
    return {key: counts.report() for key, counts in sorted(groups.items())}


class CommitLedger:
    """Check the new-sample ledger independently from text accuracy.

    Each timestamped word goes exactly once to the utterance containing its
    midpoint. Split intervening quiet gaps (or overlaps) at their midpoint.
    This counts hallucinations in quiet gaps, and can penalize timing errors.
    """
    def __init__(self, rows, *, collect_whole_text=False):
        self.cuts = [(a['end_sample'] + b['start_sample']) // 2 for a, b in zip(rows, rows[1:])]
        if self.cuts != sorted(self.cuts):
            raise ValueError('Expected utterances in time order')
        self.hypotheses = [''] * len(rows)
        self.text = [] if collect_whole_text else None
        self.seams = []
        self.end = self.count = self.missing = self.duplicates = self.overlap = 0

    def accept(self, event):
        if event.start_sample >= event.end_sample:
            raise ValueError('Invalid commit range')
        if event.segment_index != self.count:
            raise ValueError('Unexpected segment index')
        self.count += 1
        self.missing += max(0, event.start_sample - self.end)
        self.overlap += max(0, min(self.end, event.end_sample) - event.start_sample)
        self.duplicates += int(event.start_sample < self.end)
        if self.end:
            self.seams.append(event.start_sample)
        self.end = max(self.end, event.end_sample)
        if self.text is not None:
            self.text.append(event.text)
        if event.text.strip() and not event.words:
            raise ValueError('Benchmark requires word timestamps')
        previous = None
        for word in event.words:
            i = bisect_right(self.cuts, (word.start_sample + word.end_sample) // 2)
            if previous != i and self.hypotheses[i]:
                self.hypotheses[i] += ' '
            self.hypotheses[i] += word.text
            previous = i

    def report(self, samples, outcome):
        tail = max(0, samples - self.end)
        complete = (outcome.state == 'completed' and not outcome.gaps and not self.missing
                    and not self.overlap and self.end == samples == outcome.input_range.end_sample
                    and outcome.input_range.start_sample == outcome.confirmed_range.start_sample == 0
                    and outcome.confirmed_range.end_sample == samples
                    and outcome.pending_tail_range.start_sample == samples
                    and outcome.pending_tail_range.end_sample == samples
                    and self.count == outcome.segment_index)
        return {'state': outcome.state, 'complete': complete, 'segments': self.count,
                'committed_samples': self.end - self.missing, 'expected_samples': samples,
                'gap_samples': self.missing, 'overlap_samples': self.overlap,
                'duplicate_commits': self.duplicates, 'missing_tail_samples': tail,
                'reported_gaps': len(outcome.gaps)}


class TimedEngine:
    def __init__(self, backend, model, language, threads):
        start = perf_counter()
        if backend in ('pocketsphinx', 'pocketsphinx-fast'):
            self.engine = voice.PocketSphinxRecognizer(fast=backend == 'pocketsphinx-fast')
        else:
            self.engine = voice.FasterWhisperRecognizer(model=model, language=language, cpu_threads=threads)
        self.load = perf_counter() - start
        self.times = []

    def recognize(self, pcm, *, initial_prompt):
        start = perf_counter()
        result = tuple(self.engine.recognize(pcm, initial_prompt=initial_prompt))
        self.times.append(perf_counter() - start)
        return result

    def timing(self, wall, read, duration):
        inference = sum(self.times)
        return {'audio_s': duration, 'cold_construct_s': self.load, 'read_resample_s': read,
                'inference_s': inference, 'inference_calls': len(self.times),
                'first_inference_s': self.times[0] if self.times else None,
                'warm_mean_inference_s': ((inference - self.times[0]) / (len(self.times) - 1)
                                          if len(self.times) > 1 else None),
                'decode_overhead_s': wall - read - self.load - inference,
                'wall_s': wall, 'rtf': wall / duration, 'peak_rss_kib': _max_rss_kib()}


def isolated(rows, root, engine, started):
    hypotheses = []
    read = samples = 0
    for row in rows:
        t = perf_counter()
        pcm = b''.join(voice.iter_wav_pcm(root / row['wav']))
        read += perf_counter() - t
        samples += len(pcm) // 2
        words = engine.recognize(pcm, initial_prompt='')
        hypotheses.append(''.join(w.text for w in words))
    timing = engine.timing(perf_counter() - started, read, samples / RATE)
    return {'timing': timing, 'scores': score(rows, hypotheses)}


def legacy(wav, rows, duration):
    """The existing bounded, one-shot API only. Never silently segment it."""
    started = perf_counter()
    try:
        text = voice.transcribe(wav)
    except voice.InvalidAudioError as error:
        return {'error': str(error), 'wall_s': perf_counter() - started}
    wall = perf_counter() - started
    return {'timing': {'audio_s': duration, 'wall_s': wall, 'rtf': wall / duration,
                       'peak_rss_kib': _max_rss_kib()},
            'whole_wer': asdict(word_error_rate(' '.join(row['text'] for row in rows), text))}


def long_file(wav, rows, duration, engine, started, segment_seconds):
    matched = duration <= voice.MAX_CLIP_SECONDS and all(row['lang'] == 'en' for row in rows)
    ledger = CommitLedger(rows, collect_whole_text=matched)
    session = voice.LongAudioSession(engine, segment_seconds=segment_seconds,
                                     collect_text=False, on_segment=ledger.accept)
    chunks = iter(voice.iter_wav_pcm(wav))
    read = 0.0
    while True:
        t = perf_counter()
        pcm = next(chunks, None)
        read += perf_counter() - t
        if pcm is None or session.feed(pcm) != len(pcm):
            break
    outcome = session.finish()
    timing = engine.timing(perf_counter() - started, read, duration)
    samples = duration * RATE
    transport = ledger.report(samples, outcome)
    report = {'timing': timing, 'transport': transport}
    if not transport['complete']:
        return report  # Never score a partial transcript as a completed file.
    report['scores'] = score(rows, ledger.hypotheses, samples, ledger.seams)
    if ledger.text is not None:
        # Also score unpartitioned text for a matched one-shot comparison.
        reference = ' '.join(row['text'] for row in rows)
        report['whole_wer'] = asdict(word_error_rate(reference, ' '.join(ledger.text)))
    # Same final speech in isolation, retaining any noise in the original WAV.
    final = rows[-1]
    if final['role'] != 'final':
        raise ValueError('Expected a labeled final sentence')
    with wave.open(str(wav), 'rb') as f:
        f.setpos(final['start_sample'])
        audio = f.readframes(final['end_sample'] - final['start_sample'])
    words = engine.recognize(audio, initial_prompt='')
    label, metric = METRICS[final['lang']]
    short_rate = metric(final['text'], ''.join(w.text for w in words)).rate
    long_rate = metric(final['text'], ledger.hypotheses[-1]).rate
    report['tail'] = {'metric': label, 'standalone': short_rate, 'in_context': long_rate,
                      'drift_pp': 100 * (long_rate - short_rate), 'exact': long_rate == 0}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('manifest', type=Path, help='clips.json or <series>-<seconds>.json')
    parser.add_argument('--backend', choices=('legacy', 'pocketsphinx', 'faster-whisper'), required=True)
    parser.add_argument('--fast', action='store_true', help='PocketSphinx narrower search')
    parser.add_argument('--model', default='base', help='Pre-cached faster-whisper model')
    parser.add_argument('--threads', type=int, default=4)
    parser.add_argument('--segment-seconds', type=float, default=30)
    parser.add_argument('--clips-language', choices=tuple(METRICS), help='Required only for clips.json')
    args = parser.parse_args()
    if args.fast:
        if args.backend != 'pocketsphinx':
            parser.error('--fast requires --backend pocketsphinx')
        args.backend = 'pocketsphinx-fast'
    data = json.loads(args.manifest.read_text(encoding='utf-8'))
    rows = data['utterances']
    clips = args.manifest.name == 'clips.json'
    if clips != bool(args.clips_language):
        parser.error('Use --clips-language only and always with clips.json')
    if clips:
        rows = [row for row in rows if row['lang'] == args.clips_language]
    if not rows or data['sample_rate'] != RATE:
        parser.error('Expected nonempty 16 kHz manifest')
    langs = {row['lang'] for row in rows}
    language = next(iter(langs)) if langs in ({'en'}, {'zh'}) else None
    if args.backend != 'faster-whisper' and language != 'en':
        parser.error('PocketSphinx only supports English in this benchmark')
    wav = args.manifest.with_suffix('.wav')
    info = {'backend': args.backend, 'manifest': args.manifest.name, 'language': language or 'auto',
            'backend_version': version('faster-whisper' if args.backend == 'faster-whisper' else 'pocketsphinx')}
    if args.backend == 'faster-whisper':
        info.update(model=args.model, threads=args.threads)
    if clips:
        info['clips_language'] = args.clips_language
    if args.backend == 'legacy':
        if clips:
            parser.error('Use an assembled WAV for legacy one-shot comparisons')
        result = legacy(wav, rows, data['duration_seconds'])
    else:
        started = perf_counter()
        engine = TimedEngine(args.backend, args.model, language, args.threads)
        if clips:
            result = isolated(rows, args.manifest.parent, engine, started)
        else:
            info['segment_seconds'] = args.segment_seconds
            result = long_file(wav, rows, data['duration_seconds'], engine, started, args.segment_seconds)
    print(json.dumps({**info, **result}, ensure_ascii=False, indent=2))
    if not result.get('transport', {}).get('complete', True):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
