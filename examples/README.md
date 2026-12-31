# Examples

Run them from the repository root. Those with `--demo` need no model and no microphone. They print transcript text, so treat the output like the recording.

| Command | Shows |
| --- | --- |
| `python3 examples/full_flow.py --demo` | Complete v0.4 model-free flow: offline model readiness, speak with 0..1 level, detach/switch/reattach views with fixed target, explicit stop, auto review, undo, learn personal term across 2 recordings, and speak again |
| `node examples/full_flow.mjs --demo` | The same full end-to-end flow in TypeScript / Node 24+ without a model |
| `python3 examples/review_live.py --demo` | 30-second model-free walkthrough: preview, final commit, post-utterance review fixes, undo, and redo |
| `node examples/review_live.mjs --demo` | The same preview -> commit -> review -> undo flow in TypeScript / Node 24+ |
| `python3 examples/live.py --demo` | Partial and final text with a stand-in engine. With a WAV file it uses your engine |
| `local-voice-live stream < audio.raw \| node examples/live_view.mjs` | The event stream as captions in a terminal. `audio.raw` is mono 16 kHz PCM16 |
| `node examples/live_view.mjs --demo` | The same with made-up events, one of them a gap |
| `node examples/long.mjs` | An indexed session with an error and a resume |
| [browser-capture/](browser-capture/) | Microphone capture in a page, with missing audio named |
| `python3 examples/cli_transcribe.py --demo` | Partial, correction, one final with the clip tools |
| `python3 examples/headless_stream.py --demo --json`, `node examples/headless_stream.mjs --demo --json` | A consumer without a user interface |
| `python3 -O examples/replay_parity.py --json` | Python and TypeScript agree on one stream |
| `python3 examples/fault_scenarios.py --scenario all --json`, `node examples/fault_scenarios.mjs --scenario all --json` | Disconnect, no device, permission denied |

The Node examples need `npm ci && npm run build` once. For the page, run `node site/serve.mjs --root .` and open `http://127.0.0.1:4321/examples/browser-capture/`.
