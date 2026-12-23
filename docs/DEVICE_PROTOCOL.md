# Device test protocol

Automated tests never open a microphone. Use this protocol on a real device, and publish only the result table: no audio and no transcript.

## Before you start

1. Write down the commit, device, operating system, browser or recorder, microphone, engine and model.
2. Use text that you may read aloud and publish. Do not record other people.
3. Use a new recording ID for each test, and pass a journal.
4. Read aloud a numbered list: "one", "two", "three". A missing number shows lost audio at once.

## Measure

For each test, write down:

- **Length:** the clock time against `endSample / 16000`. The difference must be below 0.5 s, plus 0.1% for clock drift.
- **Order and coverage:** segments follow each other from sample 0, with no hole and no overlap.
- **Loss:** each missing number is inside a named gap.
- **End:** exactly one `end` event, or one error that names the fix.

## Tests

| # | Test | Steps | Pass when |
| --- | --- | --- | --- |
| 1 | Built-in microphone | Read 1 to 30, stop | All numbers, no gap |
| 2 | Quiet speech | The same at a whisper, 1 m away | Text, or silence commits that show the level |
| 3 | Permission denied | Refuse the prompt | A message with the fix. No recording starts |
| 4 | Permission revoked | Revoke it while you read | Capture stops. All text before that moment is kept |
| 5 | Bluetooth headset connects | Start with the built-in microphone, connect a headset at 10 | Recording goes on, or a gap. The rate can change |
| 6 | Bluetooth headset disconnects | The reverse | The same |
| 7 | USB microphone unplugged | Unplug it at 10 | Capture ends with a message, or a gap. Text is kept |
| 8 | Sleep and wake | Close the lid for 60 s at 10, open it, go on | A gap of 60 s ± 1 s, then text again |
| 9 | Background | Move the app or tab to the background for 5 minutes and read on | All numbers, or a named gap |
| 10 | Another app takes the microphone | Start a call in another app | A named gap or a message |
| 11 | Busy processor | Run a full build during the test | `feed` never blocks. Overruns are named gaps |
| 12 | Process killed | `kill -9` at 20, start again with the same ID | Every commit is there once. The spool adds the rest |
| 13 | Full disk | Fill the journal's volume | `storage-failed`. After you free space, `resume()` loses nothing |
| 14 | 4 hours | Play a long public-domain recording at 1x into the microphone | Length and coverage as above. Memory at 4 h within 5 MB of memory at 10 min, without the model |
| 15 | 8 hours | The same | The same |

For tests 14 and 15, sample memory each minute. On a battery, also write down the charge at the start and at the end.

[examples/browser-capture](../examples/browser-capture/) covers the capture side of tests 1 to 10 without an engine: it shows the missing audio, and the saved WAV keeps every gap as silence.

## Result table

| Test | Commit | Device and system | Microphone | Engine | Clock s | Audio s | Gaps | Pass |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| | | | | | | | | |

A file that is replayed at 1x is a simulation. Do not enter it here.

No result has been recorded yet.
