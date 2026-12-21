# Open Local Voice Runtime handoff

The offline Python decoder and the optional TypeScript event parser are independent. Call parseVoiceStreamEvent on wire text. Create a reducer per recording. A revision replaces its preview and a final locks its segment.

## Start here

Read [requirements](REQUIREMENTS.md) and [architecture](ARCHITECTURE.md). Exercise `createVoiceStreamTranscriptReducer()` before changing the implementation.

A speaker cancels dictation and starts again. A late final from the first recording must never affect the second draft.

## Next change

Test silence, odd sample counts, wrong sample rates, truncated headers and duplicate finals. Verify an entire WAV and PCM chunks separately.

See [the roadmap](ROADMAP.md) and [verification steps](TESTING.md). Record the commit, operating system, exact command and any unverified case when handing work to the next maintainer. Pass only public, reproducible examples between projects.

## Related library

[Open Note Editor](https://github.com/phil8-li/open-note-editor) — Use an explicit speech adapter and a confirmation step before inserting text.
