# Contributing

Thank you for your help. [AGENTS.md](AGENTS.md) has the map of the files, the rules that a change must keep, and the steps for a feature and a release. It is written for people and for coding agents.

## Set up

You need Node.js 24 or later and Python 3.10 or later. The tests need no Python package.

```sh
git clone https://github.com/phil8-li/open-local-voice-runtime.git && cd open-local-voice-runtime
npm ci
npm run test:regression
```

To run an engine, use a virtual environment and `pip install '.[mlx]'` on Apple silicon, or `pip install '.[whisper]'` elsewhere. `pip install` copies the code, so repeat it after a change, or run `python -m local_voice_runtime` from the repository root.

## Before a pull request

```sh
npm run test:regression                 # Types, Node tests, Python tests
git status --porcelain -- dist          # Commit dist/ when you changed src/
npm pack --dry-run                      # Only dist/, README, LICENSE and package.json
node site/aeo-gen.mjs --check && node site/check.mjs --only static && node site/aeo-audit.mjs
```

- A fix comes with a test that fails without it.
- Say in the commit message why the change exists.
- Add a line to [CHANGELOG.md](CHANGELOG.md) when a user can see the change.
- Never commit real speech, transcripts or audio with an unclear license.

[Tests](docs/TESTING.md) lists the other commands and how to score your own recordings.

## The landing page

The page in `site/` has no build step and imports the real `dist/index.js`.

```sh
node site/stage.mjs                     # Copies the published files into .site/
node site/serve.mjs --root .site --subpath /open-local-voice-runtime/
```

Then open `http://127.0.0.1:4321/open-local-voice-runtime/`. `site/entity.json` holds the facts, and `node site/aeo-gen.mjs` writes `index.md`, `setup.md`, `llms.txt`, `compare/`, `robots.txt` and `sitemap.xml` from it: do not edit those by hand. When you change a token in `site/styles.css`, change it in the head of [DESIGN.md](DESIGN.md) too.

## Report a bug

[Troubleshooting](docs/TROUBLESHOOTING.md#report-a-bug) says what to include. Do not attach recordings or journals.
