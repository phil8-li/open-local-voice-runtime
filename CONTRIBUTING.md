# Contributing to Open Local Voice Runtime

Thank you for helping improve **Open Local Voice Runtime**. This repository contains an independent offline Python decoder (`local_voice.py`), a zero-dependency TypeScript stream/session runtime (`src/index.ts`), a WER/CER evaluation harness (`bench_wer_cer.py`), and a zero-build static landing site (`site/`).

## Prerequisites

- **Node.js 24+** (`npm ci` installs only `typescript` as a devDependency)
- **Python 3.10+** (standard library is enough for all 68 model-independent tests; install into a virtual environment with `pip install .` when exercising PocketSphinx)

## Local development workflow

1. Fork and clone the repository, then install Node dev dependencies:
   ```sh
   npm ci
   ```
2. Run the full TypeScript and Python test suites (85 tests total):
   ```sh
   npm run typecheck
   npm test
   python3 -m unittest -v
   ```
3. Keep compiled `dist/` synchronized whenever you edit `src/index.ts`:
   ```sh
   npm run build
   git diff --exit-code dist/
   ```
4. Verify package cleanliness so `site/` tooling never enters npm or Python artifacts:
   ```sh
   npm pack --dry-run
   ```

## Working on the landing page (`site/`)

The landing page imports the real compiled `./dist/index.js` module with zero bundling:

```sh
# Stage allowlisted static output + dist/ into .site/
node site/stage.mjs

# Serve locally on http://127.0.0.1:4321/open-local-voice-runtime/
node site/serve.mjs --root .site --subpath /open-local-voice-runtime/

# Run static checks and SEO/AEO checks
node site/aeo-gen.mjs --check
node site/check.mjs --only static
node site/aeo-audit.mjs
```

When updating tokens in `site/styles.css` (`:root` block), update the matching YAML frontmatter in `DESIGN.md` so `site/check.mjs` stays green.

## Pull request checklist

- [ ] `npm run typecheck && npm test` passes (all TypeScript tests)
- [ ] `python3 -m unittest -v` passes (all Python tests)
- [ ] `dist/` matches `npm run build` if `src/` changed
- [ ] `package.json#files` still ships `["dist"]` only
- [ ] `node site/check.mjs --only static` and `node site/aeo-audit.mjs` pass if `site/` or docs changed
- [ ] No real speech recordings, user transcripts, or third-party licensed fixtures are committed to the repository
