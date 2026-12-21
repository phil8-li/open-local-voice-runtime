# Architecture

## Source of truth

Start in local_voice.py, src/index.ts.

The offline Python decoder and the optional TypeScript event parser are independent. Call parseVoiceStreamEvent on wire text. Create a reducer per recording. A revision replaces its preview and a final locks its segment.

## Consumer boundary

The host requests permission, provides devices, controls transport, and approves transcript insertion. No implicit network fallback or transcript logging.

## Composition

[Open Note Editor](https://github.com/phil8-li/open-note-editor) — Use an explicit speech adapter and a confirmation step before inserting text.

Treat the exported contract as the integration point. Keep optional adapters separate from the core. A breaking change needs a migration example and a way to read existing data.
