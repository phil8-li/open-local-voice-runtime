#!/usr/bin/env node
// Single-source SEO & AEO generator for Open Local Voice Runtime.
// Reads site/entity.json and updates:
//   - site/index.html (<!-- AEO:JSONLD:START --> ... <!-- AEO:JSONLD:END -->)
//   - site/index.md
//   - site/setup.md
//   - site/llms.txt
//   - site/compare/index.html
//   - site/compare/index.md
//   - site/robots.txt
//   - site/sitemap.xml
//
// Usage:
//   node site/aeo-gen.mjs
//   node site/aeo-gen.mjs --check
//   node site/aeo-gen.mjs --set pythonTests=N --set typescriptTests=N --set pinnedSha=SHA
//
// --set changes site/entity.json first. pinnedSha also replaces the old pin in README.md and site/index.html.

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SITE_DIR = HERE;
const CHECK_MODE = process.argv.includes("--check");
const ENTITY_PATH = path.join(SITE_DIR, "entity.json");
const E = JSON.parse(fs.readFileSync(ENTITY_PATH, "utf8"));
const settings = process.argv.flatMap((arg, i, all) => (all[i - 1] === "--set" ? [arg.split("=")] : []));
if (settings.length && CHECK_MODE) throw new Error("Use --set or --check, not both");
for (const [key, value = ""] of settings) {
  if (key === "pinnedSha") {
    if (!/^[0-9a-f]{40}$/.test(value)) throw new Error("pinnedSha must be a full commit SHA");
    const old = E.pinnedSha;
    // The page breaks the SHA for narrow screens.
    const broken = (sha) => `${sha.slice(0, 20)}<wbr>${sha.slice(20)}`;
    const files = [path.join(SITE_DIR, "..", "README.md"), path.join(SITE_DIR, "index.html")];
    const texts = files.map((file) => fs.readFileSync(file, "utf8"));
    if (!texts[0].includes(old) || !texts[1].includes(old) || !texts[1].includes(broken(old))) {
      throw new Error("README.md or site/index.html does not hold the old pin");
    }
    texts.forEach((text, i) => fs.writeFileSync(files[i], text.replaceAll(old, value).replaceAll(broken(old), broken(value))));
    E.downloadUrl = E.downloadUrl.replace(old, value);
    E.pinnedSha = value;
  } else if ((key === "pythonTests" || key === "typescriptTests") && /^[1-9]\d*$/.test(value)) {
    E.counts[key] = Number(value);
    E.counts.totalTests = E.counts.pythonTests + E.counts.typescriptTests;
  } else throw new Error(`Cannot set ${key}=${value}`);
}
if (settings.length) {
  let entity = fs.readFileSync(ENTITY_PATH, "utf8").replaceAll(/[0-9a-f]{40}/g, E.pinnedSha);
  for (const key of ["totalTests", "pythonTests", "typescriptTests"]) {
    entity = entity.replace(new RegExp(`("${key}": )\\d+`), `$1${E.counts[key]}`);
  }
  fs.writeFileSync(ENTITY_PATH, entity);
}
const BASE = E.url.replace(/\/+$/, "") + "/";

function escHtml(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function buildEntityNodes() {
  return [
    {
      "@type": "Person",
      "@id": `${BASE}#author`,
      name: E.owner.name,
      alternateName: E.owner.alternateName,
      url: E.owner.url,
      sameAs: E.owner.sameAs,
    },
    {
      "@type": "WebSite",
      "@id": `${BASE}#website`,
      url: BASE,
      name: E.siteName,
      inLanguage: "en",
      publisher: { "@id": `${BASE}#author` },
    },
    {
      "@type": "SoftwareApplication",
      "@id": `${BASE}#software`,
      name: E.name,
      alternateName: [E.packageName, E.pythonPackage],
      description: E.description,
      disambiguatingDescription: E.disambiguatingDescription,
      applicationCategory: E.applicationCategory,
      applicationSubCategory: E.applicationSubCategory,
      operatingSystem: E.operatingSystem,
      softwareRequirements: E.softwareRequirements,
      softwareVersion: E.softwareVersion,
      programmingLanguage: E.programmingLanguage,
      runtimePlatform: E.runtimePlatform,
      license: E.license,
      isAccessibleForFree: true,
      offers: {
        "@type": "Offer",
        price: "0",
        priceCurrency: "USD",
      },
      url: BASE,
      downloadUrl: E.downloadUrl,
      codeRepository: E.codeRepository,
      featureList: E.featureList,
      author: { "@id": `${BASE}#author` },
      publisher: { "@id": `${BASE}#author` },
      sameAs: E.sameAs,
      dateModified: E.updatedDate,
    },
    {
      "@type": "SoftwareSourceCode",
      "@id": `${BASE}#source`,
      name: E.name,
      description: E.description,
      url: BASE,
      codeRepository: E.codeRepository,
      programmingLanguage: E.programmingLanguage,
      runtimePlatform: E.runtimePlatform,
      version: E.softwareVersion,
      license: E.license,
      author: { "@id": `${BASE}#author` },
      image: E.ogImage,
    },
  ];
}

function buildHomeJsonLd() {
  return {
    "@context": "https://schema.org",
    "@graph": [
      ...buildEntityNodes(),
      {
        "@type": "WebPage",
        "@id": `${BASE}#webpage`,
        url: BASE,
        name: E.title,
        description: E.description,
        isPartOf: { "@id": `${BASE}#website` },
        about: [{ "@id": `${BASE}#software` }, { "@id": `${BASE}#source` }],
        author: { "@id": `${BASE}#author` },
        inLanguage: "en",
        dateModified: E.updatedDate,
      },
    ],
  };
}

function buildCompareJsonLd() {
  return {
    "@context": "https://schema.org",
    "@graph": [
      ...buildEntityNodes(),
      {
        "@type": "WebPage",
        "@id": `${E.compareUrl}#webpage`,
        url: E.compareUrl,
        name: `Compare ${E.name} with local & cloud speech runtimes`,
        description: E.comparison.summary,
        isPartOf: { "@id": `${BASE}#website` },
        about: [{ "@id": `${BASE}#software` }, { "@id": `${BASE}#source` }],
        author: { "@id": `${BASE}#author` },
        breadcrumb: { "@id": `${E.compareUrl}#breadcrumb` },
        inLanguage: "en",
        dateModified: E.updatedDate,
      },
      {
        "@type": "BreadcrumbList",
        "@id": `${E.compareUrl}#breadcrumb`,
        itemListElement: [
          { "@type": "ListItem", position: 1, name: E.name, item: BASE },
          { "@type": "ListItem", position: 2, name: "Compare", item: E.compareUrl },
        ],
      },
      {
        "@type": "FAQPage",
        "@id": `${E.compareUrl}#faq`,
        mainEntity: E.comparison.faq.map((item) => ({
          "@type": "Question",
          name: item.question,
          acceptedAnswer: {
            "@type": "Answer",
            text: item.answer,
          },
        })),
      },
    ],
  };
}

function injectJsonLd(html, jsonLd) {
  const start = "<!-- AEO:JSONLD:START -->";
  const end = "<!-- AEO:JSONLD:END -->";
  const i = html.indexOf(start);
  const j = html.indexOf(end);
  if (i < 0 || j < 0 || j <= i) {
    throw new Error("site/index.html missing AEO:JSONLD markers");
  }
  const block = `${start}\n    <script type="application/ld+json">${JSON.stringify(jsonLd)}</script>\n    ${end}`;
  return html.slice(0, i) + block + html.slice(j + end.length);
}

function injectFacts(html) {
  return html.replace(/(data-fact="(\w+)">)\d+/g, (_, open, key) => `${open}${E.counts[key]}`);
}

function generateIndexMd() {
  const c = E.counts;
  return `# ${E.name}

> ${E.disambiguatingDescription}

- **Author:** [${E.owner.name} (${E.owner.alternateName})](${E.owner.url}) (\`${E.owner.handle}\`)
- **License:** ${E.licenseName}
- **Version:** v${E.softwareVersion} (active 0.x release)
- **Live Site:** ${BASE}
- **Repository:** ${E.codeRepository}
- **npm Package:** \`${E.packageName}\` (Node 24+ ESM, ${c.npmRuntimeDeps} runtime dependencies)
- **Python Package / CLI:** \`${E.pythonPackage}\` / \`${E.cliCommand}\`, \`${E.liveCommand}\` (Python 3.10+)

## Core user outcome

A speaker cancels dictation and starts again. A late final from the first recording must never affect the second draft.

## Verified bounds and counts

| Metric | Verified value |
| --- | --- |
| Automated tests | ${c.totalTests} total (${c.pythonTests} Python \`unittest\` + ${c.typescriptTests} Node 24 TypeScript) |
| Runtime npm dependencies | ${c.npmRuntimeDeps} (compiled ESM in \`dist/index.js\`) |
| Audio contract | Mono ${c.sampleRateHz} Hz signed 16-bit LE PCM (32,000 bytes/s) |
| Maximum whole WAV clip | ${c.maxClipSeconds} seconds (4,800,000 frames / ${c.maxClipBytes.toLocaleString()} bytes) |
| Maximum WAV metadata chunks | ${c.maxWavChunks.toLocaleString()} chunks scanned before recognizer startup |
| Wire JSON & text bounds (TS) | ${c.maxWireBytes.toLocaleString()} UTF-8 wire bytes / ${c.maxTextBytes.toLocaleString()} UTF-8 text bytes |
| Default queue bounds | ${c.defaultMaxBufferedEvents} buffered events (TS circular FIFO) / ${c.defaultMaxBufferedChunks} chunks (Python \`DecodeSession\`) |
| Default segment cap (TS) | ${c.defaultMaxSegments.toLocaleString()} segments per session/reducer |

## Capabilities

${E.featureList.map((f) => `- ${f}`).join("\n")}

## Quickstart

### Live and long speech-to-text

\`\`\`sh
git clone ${E.codeRepository}.git
cd open-local-voice-runtime
pip install '.[mlx]'       # Apple silicon. Every other machine: '.[whisper]'
python examples/live.py --demo
hf download mlx-community/Qwen3-ASR-0.6B-8bit    # Every other machine: Systran/faster-whisper-small
${E.liveCommand} doctor
${E.liveCommand} transcribe meeting.wav
\`\`\`

### Short clips with PocketSphinx

\`\`\`sh
git clone ${E.codeRepository}.git
cd open-local-voice-runtime && pip install .
ffmpeg -i input.m4a -ac 1 -ar 16000 -c:a pcm_s16le clip.wav
local-voice clip.wav
\`\`\`

### TypeScript recording-isolated voice sessions

\`\`\`sh
npm install ${E.downloadUrl}
\`\`\`

\`\`\`ts
import { createRecordingRouter } from "${E.packageName}";

const router = createRecordingRouter({ maxRecordings: 16, maxBufferedEvents: 256 });
const rec = router.register("rec-B", {
  onReleaseDevice: () => console.log("release the microphone"),
  onTerminal: ({ status }) => console.log(status),
});
router.push({ type: "transcript", recordingId: "rec-B", segmentId: "s1", revision: 0, text: "Go forward ten meters.", isFinal: true });
console.log(rec.drainEvents()[0]?.text); // Go forward ten meters.
\`\`\`

## Further reading

- [Coding-agent setup runbook](./setup.md)
- [Runtime comparison & FAQ](./compare/index.md)
- [llms.txt index](./llms.txt)
- [API reference](${E.codeRepository}/blob/main/docs/API.md)
- [Architecture](${E.codeRepository}/blob/main/docs/ARCHITECTURE.md)
- [Performance, with the missed targets](${E.codeRepository}/blob/main/docs/PERFORMANCE.md)
- [Limitations](${E.codeRepository}/blob/main/docs/LIMITATIONS.md)
- [Tests](${E.codeRepository}/blob/main/docs/TESTING.md)
`;
}

function generateSetupMd() {
  return `# ${E.name} — Setup Runbook for Coding Agents & Developers

This runbook provides exact, deterministic commands to install, verify, and integrate **${E.name}** \`v${E.softwareVersion}\` (\`${E.packageName}\` and Python \`${E.pythonPackage}\`) by [${E.owner.name} (${E.owner.alternateName})](${E.owner.url}) (\`${E.owner.handle}\`).

## Prerequisites

- **TypeScript / ESM runtime**: Node.js 24+ (zero runtime npm dependencies; \`typescript\` is a devDependency for building).
- **Python offline decoder**: Python 3.10+ (the standard library runs the ${E.counts.pythonTests} tests; tests of an installed engine skip without it; \`pocketsphinx>=5.0.4,<6\` is installed when running \`pip install .\` for default US English CPU decoding).
- **Audio conversion (optional)**: \`ffmpeg\` to normalize recordings into mono 16 kHz signed 16-bit LE PCM WAV.

## Path 1 — Install the TypeScript package (no Python required)

\`\`\`sh
npm install ${E.downloadUrl}
\`\`\`

### Smoke verification (Node 24+ ESM)

\`\`\`sh
node --input-type=module -e '
import assert from "node:assert/strict";
import {
  parseVoiceStreamEvent,
  createVoiceStreamTranscriptReducer,
  createVoiceSession,
  createRecordingRouter,
} from "${E.packageName}";

const router = createRecordingRouter({ maxRecordings: 8, maxBufferedEvents: 64 });
const recA = router.register("rec-A");
const parsed = parseVoiceStreamEvent(JSON.stringify({
  type: "transcript", recordingId: "rec-A", segmentId: "s1", revision: 0, text: "draft a", isFinal: false
}));
assert.ok(parsed);
assert.equal(router.push(parsed).status, "accepted");
assert.equal(recA.cancel("restarted").status, "cancelled");

const recB = router.register("rec-B");
assert.equal(
  router.push({ type: "transcript", recordingId: "rec-A", segmentId: "s1", revision: 1, text: "late final", isFinal: true }).reason,
  "recording-mismatch"
);
assert.equal(
  router.push({ type: "transcript", recordingId: "rec-B", segmentId: "s1", revision: 0, text: "clean draft", isFinal: true }).status,
  "accepted"
);
assert.equal(recB.drainEvents()[0].text, "clean draft");
console.log("OK: recording isolation verified");
'
\`\`\`

## Path 2 — Install the Python decoder & CLI

\`\`\`sh
git clone ${E.codeRepository}.git
cd open-local-voice-runtime
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/local-voice --help
\`\`\`

Convert any input recording to the required WAV contract and transcribe offline:

\`\`\`sh
ffmpeg -i input.m4a -ac 1 -ar 16000 -c:a pcm_s16le clip.wav
.venv/bin/local-voice clip.wav
\`\`\`

Add live text and a multilingual engine:

\`\`\`sh
.venv/bin/python -m pip install '.[mlx]'     # Apple silicon. Every other machine: '.[whisper]'
.venv/bin/${E.liveCommand} doctor             # Names what is missing and the command that installs it
.venv/bin/${E.liveCommand} transcribe clip.wav
\`\`\`

## Run full repository verification (${E.counts.totalTests} tests)

\`\`\`sh
npm ci
npm run typecheck
npm test
python3 -m unittest -v
python3 bench_wer_cer.py --json
\`\`\`

Expected results:
- \`npm test\`: ${E.counts.typescriptTests} passing Node 24 tests, 0 failures.
- \`python3 -m unittest -v\`: ${E.counts.pythonTests} Python tests, 0 failures. Tests of an engine that is not installed are skipped.
- \`git diff --exit-code dist/\`: clean (compiled \`dist/\` matches \`src/\`).

## Failure handling & consumer rules

1. **Never recycle a \`recordingId\`**: \`createRecordingRouter\` deletes terminated IDs on teardown and does not keep tombstones. Generate a fresh ID per recording.
2. **Handle backpressure explicitly**: When \`session.push()\` returns \`{ status: "backpressure" }\` (or Python \`DecodeSession.feed()\` returns \`False\`), call \`drain()\` / \`drainEvents()\` and retry. Control events (\`end\`, \`error\`) are never blocked by backpressure.
3. **Never log raw transcripts**: Retain \`stats()\` for telemetry; it deliberately excludes recording IDs, transcript text, and error reasons.
4. **Invalid WAV inputs**: Catch \`InvalidAudioError\` (subclass of \`ValueError\`) and re-encode to mono 16 kHz signed 16-bit LE PCM within 5 minutes (9,600,000 bytes).
5. **Lost audio**: A live recording can complete with gaps. Check \`gaps\` before you treat its text as whole.
6. **Stored speech**: A journal holds transcript text and a spool holds audio. Both are off unless the host passes them.
7. **Accuracy on your speech**: Run \`bench_live.py manifest.json --json\` with your engine and licensed recordings that stay outside the repo. PocketSphinx knows US English only.
`;
}

function generateLlmsTxt() {
  return `# ${E.name}

> ${E.disambiguatingDescription}

## Primary surfaces

- [Landing page](${BASE}): Interactive recording-isolation monitor, session/fault lab powered by \`./dist/index.js\`, 16 kHz PCM/WAV validator, and English WER / Chinese CER diff calculator.
- [Markdown overview](${BASE}index.md): Flattened specification, verified counts, and API summary for crawlers and LLMs.
- [Setup runbook](${BASE}setup.md): Exact Python 3.10+ and Node 24+ install, smoke verification, and failure-handling instructions for coding agents.
- [Comparison & FAQ](${BASE}compare/index.md): Feature matrix comparing Open Local Voice Runtime with whisper.cpp, browser Web Speech API, and cloud STT SDKs.
- [Complete single-file documentation](${BASE}llms-full.txt): Combined overview, setup runbook, comparison matrix, and FAQ.

## Repository documentation

- [README](${E.codeRepository}/blob/main/README.md)
- [API reference](${E.codeRepository}/blob/main/docs/API.md)
- [Troubleshooting](${E.codeRepository}/blob/main/docs/TROUBLESHOOTING.md)
- [Performance](${E.codeRepository}/blob/main/docs/PERFORMANCE.md)
- [Limitations](${E.codeRepository}/blob/main/docs/LIMITATIONS.md)
- [Compatibility](${E.codeRepository}/blob/main/docs/COMPATIBILITY.md)
- [Migration](${E.codeRepository}/blob/main/docs/MIGRATION.md)
- [Architecture](${E.codeRepository}/blob/main/docs/ARCHITECTURE.md)
- [Product requirements](${E.codeRepository}/blob/main/docs/REQUIREMENTS.md)
- [Tests and measurements](${E.codeRepository}/blob/main/docs/TESTING.md)
- [Maintainer handoff](${E.codeRepository}/blob/main/docs/HANDOFF.md)
- [Contributing guide](${E.codeRepository}/blob/main/CONTRIBUTING.md)
- [AGENTS.md: map, rules, features and releases](${E.codeRepository}/blob/main/AGENTS.md)

## Install (v${E.softwareVersion})

TypeScript receiver (Node 24+ ESM, pinned GitHub tarball — not on the npm registry):

\`\`\`sh
npm install ${E.downloadUrl}
\`\`\`

Python live runtime & CLI (Python 3.10+, from source — not on PyPI):

\`\`\`sh
git clone ${E.codeRepository}.git
cd open-local-voice-runtime && pip install '.[whisper]'
\`\`\`

## Verified key facts

- Version & maturity: \`v${E.softwareVersion}\` (active 0.x release; page updated ${E.updatedDate}; see docs/COMPATIBILITY.md for tested runtimes)
- License: MIT (PocketSphinx \`>=5.0.4,<6\` is a separate Python dependency; other engines are optional extras)
- Author: [${E.owner.name} (${E.owner.alternateName})](${E.owner.url}) (\`${E.owner.handle}\`)
- Tests: ${E.counts.totalTests} passing (${E.counts.pythonTests} Python + ${E.counts.typescriptTests} Node 24 TypeScript)
- npm package: \`${E.packageName}\` (Node 24+ ESM, ${E.counts.npmRuntimeDeps} runtime dependencies)
- Pinned install tarball: ${E.downloadUrl}
- Core invariant: Late finals from cancelled recording A never affect recording B; \`onReleaseDevice\` runs once before \`onTerminal\`.
`;
}

function generateCompareMd() {
  const cmp = E.comparison;
  const header = `| ${cmp.columns.join(" | ")} |`;
  const sep = `| ${cmp.columns.map(() => "---").join(" | ")} |`;
  const body = cmp.rows.map((r) => `| ${r.join(" | ")} |`).join("\n");

  return `# Compare ${E.name} with Local and Cloud Speech Runtimes

${cmp.summary}

## Feature comparison matrix

${header}
${sep}
${body}

## When ${E.name} fits best

${cmp.whenFits.map((s) => `- ${s}`).join("\n")}

## When another tool fits better

${cmp.whenAnotherFits.map((s) => `- ${s}`).join("\n")}

## Frequently asked questions

${cmp.faq.map((q) => `### ${q.question}\n\n${q.answer}`).join("\n\n")}
`;
}

function generateCompareHtml() {
  const cmp = E.comparison;
  const jsonLd = buildCompareJsonLd();
  const title = `Compare ${E.name} — Offline Voice Runtime Matrix & FAQ`;
  const desc = `Compare Open Local Voice Runtime by ${E.owner.name} (${E.owner.alternateName}) against whisper.cpp, browser Web Speech API, and cloud STT SDKs on isolation, bounds, and offline audio.`;

  return `<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
    <title>${escHtml(title)}</title>
    <meta name="description" content="${escHtml(desc)}">
    <meta name="robots" content="index, follow, max-image-preview:large, max-snippet:-1">
    <meta name="color-scheme" content="light">
    <meta name="theme-color" content="#ffffff">
    <link rel="canonical" href="${escHtml(E.compareUrl)}">
    <link rel="icon" href="../favicon.ico" sizes="any">
    <link rel="icon" type="image/svg+xml" href="../favicon.svg">
    <link rel="alternate" type="text/markdown" href="./index.md" title="Comparison (Markdown)">
    <link rel="alternate" type="text/plain" href="../llms.txt" title="Agent index">
    <meta property="og:type" content="website">
    <meta property="og:site_name" content="${escHtml(E.siteName)}">
    <meta property="og:title" content="${escHtml(title)}">
    <meta property="og:description" content="${escHtml(desc)}">
    <meta property="og:url" content="${escHtml(E.compareUrl)}">
    <meta property="og:image" content="${escHtml(E.ogImage)}">
    <meta property="og:image:width" content="1200">
    <meta property="og:image:height" content="630">
    <meta property="og:image:alt" content="${escHtml(E.ogImageAlt)}">
    <meta name="twitter:card" content="summary_large_image">
    <meta name="twitter:title" content="${escHtml(title)}">
    <meta name="twitter:description" content="${escHtml(desc)}">
    <meta name="twitter:image" content="${escHtml(E.ogImage)}">
    <meta name="twitter:image:alt" content="${escHtml(E.ogImageAlt)}">
    <link rel="preload" href="../fonts/InstrumentSans-wdth-wght-latin.woff2" as="font" type="font/woff2" crossorigin>
    <link rel="preload" href="../fonts/FragmentMono-latin.woff2" as="font" type="font/woff2" crossorigin>
    <link rel="stylesheet" href="../styles.css">
    <script type="application/ld+json">${JSON.stringify(jsonLd)}</script>
  </head>
  <body id="top">
    <a class="skip-link" href="#main">Skip to content</a>
    <header class="nav" data-nav data-on="paper">
      <a class="nav-name" href="../">${escHtml(E.name)}</a>
      <nav class="nav-links" aria-label="Page">
        <a href="../#demo" data-wide>Demo</a>
        <a href="../#start">How to use it</a>
        <a href="${escHtml(E.codeRepository)}">GitHub</a>
      </nav>
    </header>
    <main id="main" tabindex="-1">
      <article class="wrap doc">
        <h1 class="section-title">Compare ${escHtml(E.name)} with local and cloud runtimes</h1>
        <p>${escHtml(cmp.summary)}</p>
        <div class="table" role="region" aria-label="Comparison" tabindex="0">
          <table>
            <thead><tr>${cmp.columns.map(col => `<th scope="col">${escHtml(col)}</th>`).join("")}</tr></thead>
            <tbody>
              ${cmp.rows.map(([feature, ...cells]) => `<tr><th scope="row">${escHtml(feature)}</th>${cells.map(cell => `<td>${escHtml(cell)}</td>`).join("")}</tr>`).join("\n              ")}
            </tbody>
          </table>
        </div>
        <h2>When Open Local Voice Runtime fits</h2>
        <ul>${cmp.whenFits.map(item => `<li>${escHtml(item)}</li>`).join("\n          ")}</ul>
        <h2>When another tool fits better</h2>
        <ul>${cmp.whenAnotherFits.map(item => `<li>${escHtml(item)}</li>`).join("\n          ")}</ul>
        <h2 id="faq">Frequently asked questions</h2>
        ${cmp.faq.map(item => `<article class="faq-item"><h3>${escHtml(item.question)}</h3><p>${escHtml(item.answer)}</p></article>`).join("\n        ")}
      </article>
    </main>
    <footer class="footer stage-section" data-compact>
      <div class="utility">
        <nav aria-label="Project"><ul>
          <li><a href="../">${escHtml(E.name)}</a></li>
          <li><a href="${escHtml(E.codeRepository)}">GitHub</a></li>
          <li><a href="../setup.md">Setup guide</a></li>
          <li><a href="./index.md">Markdown page</a></li>
          <li><a href="../llms.txt">llms.txt</a></li>
          <li><a href="${escHtml(E.issuesUrl)}">Issues</a></li>
        </ul></nav>
        <div class="utility-end">
          <details class="notices">
            <summary>Licenses and notices</summary>
            <p><a href="${escHtml(E.codeRepository)}/blob/main/LICENSE">MIT License</a>. <a href="../fonts/OFL-InstrumentSans.txt">Instrument Sans</a> and <a href="../fonts/OFL-FragmentMono.txt">Fragment Mono</a> are licensed under the SIL Open Font License 1.1.</p>
          </details>
          <a href="#top">Back to top ↑</a>
        </div>
      </div>
    </footer>
    <script type="module">const t=()=>import("../track.js").then(m=>m.initTracking?.()).catch(()=>{});document.readyState==="complete"?t():addEventListener("load",t,{once:true});</script>
  </body>
</html>
`;
}

function generateRobotsTxt() {
  const bots = [
    "*",
    "Googlebot",
    "Google-Extended",
    "OAI-SearchBot",
    "GPTBot",
    "ChatGPT-User",
    "ClaudeBot",
    "Claude-SearchBot",
    "Claude-User",
    "PerplexityBot",
    "Perplexity-User",
    "Applebot",
    "Applebot-Extended",
    "bingbot",
  ];
  return bots.map((b) => `User-agent: ${b}\nAllow: /`).join("\n\n") + `\n\nSitemap: ${BASE}sitemap.xml\n`;
}

function generateLlmsFullTxt() {
  return `# ${E.name} — Complete Documentation

> Canonical single-file documentation combining Overview (\`index.md\`), Setup Runbook (\`setup.md\`), and Comparison & FAQ (\`compare/index.md\`).

- Site: ${BASE}
- Repository: ${E.codeRepository}
- Packages: \`${E.packageName}\` / \`${E.pythonPackage}\` v${E.softwareVersion} (${E.licenseName})
- Author: ${E.owner.name} (${E.owner.alternateName}) — ${E.owner.url}
- Index: ${BASE}llms.txt

---

${generateIndexMd().trim()}

---

${generateSetupMd().trim()}

---

${generateCompareMd().trim()}
`;
}

function generateSitemapXml() {
  const urls = [
    { loc: BASE, priority: "1.0" },
    { loc: E.compareUrl, priority: "0.8" },
    { loc: `${BASE}index.md`, priority: "0.7" },
    { loc: `${BASE}setup.md`, priority: "0.7" },
    { loc: `${BASE}llms.txt`, priority: "0.7" },
    { loc: `${BASE}llms-full.txt`, priority: "0.7" },
    { loc: `${BASE}compare/index.md`, priority: "0.6" },
  ];
  const entries = urls.map(
    (u) => `  <url>\n    <loc>${u.loc}</loc>\n    <lastmod>${E.updatedDate}</lastmod>\n    <priority>${u.priority}</priority>\n  </url>`
  ).join("\n");
  return `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n${entries}\n</urlset>\n`;
}

const indexHtmlPath = path.join(SITE_DIR, "index.html");
const currentIndexHtml = fs.readFileSync(indexHtmlPath, "utf8");
// One fixed 16 kHz mono fixture. Reproduce with:
// ffmpeg -f lavfi -i 'flite=voice=slt:text=Go forward ten meters.' -ac 1 -ar 16000 -f s16le -
// Trim to the first and last |sample| >= 500 inclusive. For each i, take rounded
// RMS over [floor(i*N/96), floor((i+1)*N/96)). Store only that envelope, not audio.
const speech = [
  648, 1527, 4910, 6939, 7996, 7497, 7347, 7804, 8123, 8148, 8752, 9493,
  8639, 3392, 209, 181, 180, 242, 2903, 6011, 5981, 6933, 6863, 6718,
  7033, 6942, 6949, 7399, 7165, 8365, 8001, 6694, 7186, 7476, 7407, 7537,
  7435, 7892, 8057, 5774, 2824, 781, 59, 450, 496, 974, 3720, 6551,
  7534, 8111, 8848, 8970, 10734, 11553, 9909, 9800, 8460, 8154, 9453, 9441,
  9297, 10102, 9298, 8339, 6435, 4557, 3660, 3856, 4083, 4863, 6159, 6139,
  5951, 6349, 6183, 6715, 5824, 6154, 5768, 6105, 6970, 7416, 7304, 6463,
  5717, 5160, 1199, 1171, 1246, 1252, 1143, 1094, 1196, 1075, 1007, 496,
];
const peak = Math.max(...speech);
function bars(samples, start = 0) {
  return samples.map((rms, i) => `<i style="--i:${i + start};--h:${Math.round(rms / peak * 100)}"></i>`).join("");
}
function injectWaves(html) {
  const ring = `<span class="cancelled">${bars(speech.slice(0, 32))}</span><span class="active">${bars(speech.slice(32), 32)}</span>`;
  const horizon = `<span class="cancelled">${bars(speech.slice(3, 8))}</span><span class="active">${bars(speech)}</span>`;
  return html.replace(/<!-- RING:START -->.*?<!-- RING:END -->/, `<!-- RING:START -->${ring}<!-- RING:END -->`)
    .replace(/<!-- HORIZON:START -->.*?<!-- HORIZON:END -->/, `<!-- HORIZON:START -->${horizon}<!-- HORIZON:END -->`);
}
const nextIndexHtml = injectWaves(injectFacts(injectJsonLd(currentIndexHtml, buildHomeJsonLd())));

const outputs = new Map([
  [indexHtmlPath, nextIndexHtml],
  [path.join(SITE_DIR, "index.md"), generateIndexMd()],
  [path.join(SITE_DIR, "setup.md"), generateSetupMd()],
  [path.join(SITE_DIR, "llms.txt"), generateLlmsTxt()],
  [path.join(SITE_DIR, "llms-full.txt"), generateLlmsFullTxt()],
  [path.join(SITE_DIR, "compare", "index.html"), generateCompareHtml()],
  [path.join(SITE_DIR, "compare", "index.md"), generateCompareMd()],
  [path.join(SITE_DIR, "robots.txt"), generateRobotsTxt()],
  [path.join(SITE_DIR, "sitemap.xml"), generateSitemapXml()],
]);

if (CHECK_MODE) {
  let drift = 0;
  for (const [file, expected] of outputs) {
    const actual = fs.existsSync(file) ? fs.readFileSync(file, "utf8") : null;
    if (actual !== expected) {
      console.error(`DRIFT: ${path.relative(SITE_DIR, file)}`);
      drift += 1;
    }
  }
  if (drift > 0) {
    console.error(`AEO-GEN CHECK FAILED (${drift} file(s) out of sync). Run: node site/aeo-gen.mjs`);
    process.exit(1);
  }
  console.log(`AEO-GEN CHECK PASS (${outputs.size} generated files in sync)`);
} else {
  for (const [file, content] of outputs) {
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, content, "utf8");
  }
  console.log(`AEO-GEN WROTE ${outputs.size} files from site/entity.json`);
}
