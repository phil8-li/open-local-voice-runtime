"""Create synthetic ASR benchmarks OUTSIDE the checkout; never used at runtime.

Requires numpy, ffmpeg and (only with --synthesize) edge-tts. Example:
    python bench_corpus.py /path/to/audio-corpus --synthesize
This sends only fixed public synthetic prompts below to Microsoft's online TTS.
Cache the generated clips: voices may change. Re-run without --synthesize to
rebuild identical playlists offline. All timestamps are 16 kHz half-open sample
ranges of entire placed clips, not word or phoneme alignments.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import wave

import numpy as np

RATE = 16_000
DURATIONS = (119, 120, 121, 299, 300, 301, 600, 1800, 3600, 7200)
VOICES = {
    'en': ('en-US-AriaNeural', 'en-US-GuyNeural'),
    'zh': ('zh-CN-XiaoxiaoNeural', 'zh-CN-YunxiNeural'),
}
TECH = ('Kubernetes', 'WebAssembly', 'ProseMirror', 'Python', 'TypeScript',
        'JavaScript', 'Docker', 'Linux', 'React', 'Android')
PEOPLE = ('林婉清', '张明远', '王小雪', '李晓东', '陈安', '刘芳', '何平', '黄小玲', '杨梅', '周雨')
ENGLISH = (
    'Check check, do not restart {tech}.',
    'Never delete the {tech} backup without permission.',
    'The {tech} course costs $49.99.',
    'Is the new {tech} release ready for testing?',
    'Save the {tech} report for December 23, 2026.',
    'Please compare both {tech} examples side by side.',
    'We counted 1280 downloads of the {tech} guide.',
    'First install {tech}. Then review the notes.',
    'Turn off the microphone during the {tech} lesson.',
    'Wait, wait, do not share the {tech} document.',
)
MANDARIN = (
    '确认确认，{name}说不要提交。', '请{name}核对费用，一共1280元。',
    '会议日期是2026年12月23日，请通知{name}。', '不是今天，{name}明天才出发。',
    '请把最新的测试结果发给{name}。', '稍等，稍等，{name}还在开会。',
    '{name}订了36张车票。', '门关好了。{name}已经到家了。',
    '听完录音之后，{name}修改了笔记。', '提醒{name}不要删除原始文件。',
)
BILINGUAL = (
    '确认确认，{name}不要重启 {tech}。', '{name}买的 {tech} 课程要1280元。',
    '请{name}在2026年12月23日升级 {tech}。', '不是今天，{name}明天才测试 {tech}。',
    '请把 {tech} 的更新记录发给{name}。', '稍等，稍等，{name}正在安装 {tech}。',
    '{name}订了36本 {tech} 教材。', '备份完成。{name}可以启动 {tech} 了。',
    '{name}正在学习如何使用 {tech}。', '提醒{name}不要删除 {tech} 示例。',
)
NUMBERS = ('1280元', '$49.99', '2026年12月23日', 'December 23, 2026', '1280', '36')
END_CODES = ('amber', 'birch', 'coral', 'diamond', 'emerald', 'falcon', 'gold', 'harbor', 'iris', 'jade')
END_ZH = ('琥珀', '白桦', '珊瑚', '钻石', '翡翠', '猎鹰', '黄金', '港口', '鸢尾', '白玉')


def prompt(lang, index, text, role):
    voice = VOICES['en' if lang == 'en' else 'zh'][(index + index // 10) % 2]
    number = next((n for n in NUMBERS if n in text), None)
    return {'id': f'{lang}-{index:03}', 'lang': lang, 'speaker': voice,
            'noise': ('clean', 'white15', 'pink15', 'clean')[index % 4] if role == 'body' else 'clean',
            'text': text, 'role': role,
            'proper_nouns': [term for term in PEOPLE + TECH if term in text],
            'numbers': [number] if number else []}


def prompts(lang):
    templates = {'en': ENGLISH, 'zh': MANDARIN, 'mixed': BILINGUAL}[lang]
    for i in range(100):
        text = templates[i % 10].format(tech=TECH[(i // 10 + i % 10) % 10], name=PEOPLE[i // 10])
        yield prompt(lang, i, text, 'body')
    for i, code in enumerate(END_CODES):
        text = {'en': f'The final code is {code}.', 'zh': f'最后的口令是{END_ZH[i]}。',
                'mixed': f'最后的口令是 {code}。'}[lang]
        yield prompt(lang, 100 + i, text, 'final')


async def synthesize(root, rows):
    import edge_tts

    semaphore = asyncio.Semaphore(8)

    async def generate(row):
        dest = clip_path(root, row)
        if dest.is_file():
            return
        async with semaphore:
            audio = bytearray()
            async for item in edge_tts.Communicate(row['text'], row['speaker']).stream():
                if item['type'] == 'audio':
                    audio.extend(item['data'])
            proc = await asyncio.create_subprocess_exec(
                'ffmpeg', '-loglevel', 'error', '-i', 'pipe:0', '-threads', '1',
                '-ac', '1', '-ar', str(RATE), '-f', 's16le', 'pipe:1',
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
            pcm, _ = await proc.communicate(audio)
            data = np.frombuffer(pcm, '<i2').astype(float)
            active = np.flatnonzero(np.abs(data) > 128)
            if proc.returncode or len(active) < RATE // 10:
                raise ValueError(f"Failed to synthesize {row['id']}")
            data = data[max(0, active[0] - 1280):active[-1] + 1281]
            data *= 14000 / np.max(np.abs(data))
            if row['noise'] != 'clean':
                rng = np.random.default_rng(int(row['id'].split('-')[-1]))
                noise = rng.standard_normal(len(data))
                if row['noise'] == 'pink15':
                    bins = np.fft.rfft(noise)
                    bins[0] = 0
                    noise = np.fft.irfft(bins / np.sqrt(1 + np.arange(len(bins))), len(data))
                noise *= np.linalg.norm(data) / np.linalg.norm(noise) / 10 ** (15 / 20)
                data += noise
            if np.max(np.abs(data)) > 32767:
                raise ValueError(f"Out-of-range audio in {row['id']}")
            save_wav(dest, np.rint(data).astype('<i2'))

    await asyncio.gather(*(generate(row) for row in rows))


def clip_path(root, row):
    key = hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()[:12]
    return root / 'clips' / f"{row['id']}-{key}.wav"


def save_wav(path, pcm):
    temporary = path.with_suffix('.tmp')
    with wave.open(str(temporary), 'wb') as out:
        out.setparams((1, 2, RATE, len(pcm), 'NONE', 'not compressed'))
        out.writeframes(pcm)
    temporary.replace(path)


def read_clip(root, row):
    path = clip_path(root, row)
    if not path.is_file():
        raise SystemExit(f'Missing {path}: pass --synthesize to generate synthetic clips online')
    with wave.open(str(path), 'rb') as inp:
        if (inp.getframerate(), inp.getnchannels(), inp.getsampwidth()) != (RATE, 1, 2):
            raise ValueError(f'Incorrect PCM format in {path}')
        pcm = np.frombuffer(inp.readframes(inp.getnframes()), '<i2')
        if len(pcm) != inp.getnframes() or not np.any(pcm):
            raise ValueError(f'Invalid clip {path}')
    return dict(row, wav=str(path.relative_to(root)), start_sample=0, end_sample=len(pcm)), pcm


def write_manifest(path, rows, **metadata):
    obj = dict(sample_rate=RATE, utterances=rows, **metadata)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def assemble(root, bank, series, seconds):
    # Start every length with the same playlist. Reserve the final sentence,
    # a 32 s silence and probes at nominal 30 s seams before filling gaps.
    langs = ('en', 'zh', 'mixed') if series == 'tri' else (series,)
    total = RATE * seconds
    audio = np.zeros(total, dtype='<i2')
    rows = []
    silence = (35 * RATE, 67 * RATE)

    def place(clip, start, role):
        row, pcm = clip
        end = start + len(pcm)
        if start < 0 or end > total or (start < silence[1] and end > silence[0]):
            raise ValueError(f'Invalid placement: {start}, {end}')
        # Mix in int32 to detect clipping instead of wrapping signed PCM16.
        mixed = np.add(audio[start:end], pcm, dtype=np.int32)
        if mixed.min() < -32768 or mixed.max() > 32767:
            raise ValueError(f'Clipping at {start}:{end}')
        audio[start:end] = mixed
        rows.append(dict(row, start_sample=start, end_sample=end, role=role))
        return end

    index = DURATIONS.index(seconds)
    last = bank[langs[-1]][100 + index]
    last_start = total - len(last[1]) - RATE // 10
    events = [(silence[0], None, 'silence'), (last_start, last, 'final')]
    probes = (0, 12, 21, 7, 39, 44, 50, 63, 74, 82, 96)
    for i, t in enumerate(range(30, seconds, 30)):
        if t == 60:
            continue
        lang = langs[i % len(langs)]
        probe = bank[lang][probes[max(0, i - 1) % len(probes)]]
        pcm = probe[1]
        # Prefer a central peak. For two-sentence probes this can instead be
        # a quiet transition between sentences, a deliberate pause case.
        a, b = len(pcm) * 2 // 5, len(pcm) * 3 // 5
        start = RATE * t - a - int(np.argmax(np.abs(pcm[a:b])))
        if start + len(pcm) + RATE // 5 <= last_start:
            events.append((start, probe, 'seam'))

    cursor = RATE // 10
    count = 0
    for boundary, probe, role in sorted(events, key=lambda event: event[0]):
        while True:
            # 37 is coprime to 100. Cycle speakers and noise, reusing each
            # language's full bank instead of looping only the first clips.
            lang = langs[count % len(langs)]
            clip = bank[lang][(37 * (count // len(langs)) + 3) % 100]
            barge = count % 17 == 2 and rows and rows[-1]['role'] == 'body'
            start = rows[-1]['end_sample'] - RATE // 2 if barge else cursor
            if start + len(clip[1]) + RATE // 5 > boundary:
                break
            cursor = place(clip, start, 'barge' if barge else 'body') + RATE // 4
            count += 1
        if probe is None:
            cursor = silence[1]
        else:
            cursor = place(probe, boundary, role) + RATE // 5

    path = root / f'{series}-{seconds}.wav'
    save_wav(path, audio)
    write_manifest(path.with_suffix('.json'), rows, duration_seconds=seconds,
                   silence_samples=silence, pcm_sha256=hashlib.sha256(audio).hexdigest())
    print(path, len(rows), 'utterances', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--synthesize', action='store_true', help='Send fixed synthetic text to Edge TTS')
    args = parser.parse_args()
    root = args.output.resolve()
    if root.is_relative_to(Path(__file__).resolve().parent):
        parser.error('Choose an output directory outside the checkout')
    (root / 'clips').mkdir(parents=True, exist_ok=True)
    bank = {}
    for lang in ('en', 'zh', 'mixed'):
        rows = list(prompts(lang))
        if args.synthesize:
            asyncio.run(synthesize(root, rows))
        bank[lang] = [read_clip(root, row) for row in rows]
        if lang == 'en':
            assemble(root, bank, 'en', 300)
    write_manifest(root / 'clips.json', [row for clips in bank.values() for row, _ in clips[:100]])
    for series in ('en', 'tri', 'zh', 'mixed'):
        for seconds in DURATIONS:
            if (series, seconds) != ('en', 300):
                assemble(root, bank, series, seconds)


if __name__ == '__main__':
    main()
