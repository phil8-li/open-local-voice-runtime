#!/usr/bin/env node
// Zero-dependency static quality gate for the Open Local Voice Runtime landing site.
// Usage: node site/check.mjs --only static

import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, "..");
const SITE = path.join(ROOT, "site");
const ENTITY = JSON.parse(fs.readFileSync(path.join(SITE, "entity.json"), "utf8"));
const CANONICAL = ENTITY.url.replace(/\/+$/, "") + "/";

const failures = [];
const notes = [];
const fail = (check, detail) => failures.push(`${check}: ${detail}`);
const pass = (check, detail) => notes.push(`OK  ${check}${detail ? ` (${detail})` : ""}`);

const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");

// Hashed internal/private terms so raw strings never appear in this public repository.
const BANNED_TERM_HASHES = new Set([
  "095b029eb35a9758", "0c29ce55e79def04", "0facb269d0e1d402", "137e2a55f90ba98a",
  "13d8e677e4660d13", "2a951c108b19c284", "2d295bc880cee85b", "41418a61d982be10",
  "50cc321fc84a3266", "5609d8ee246803bf", "693b286515bd1dd0", "7287afc74731c5aa",
  "9918f0455cefecd7", "a87019a8f194cdb9", "b77e09445a1212b7", "c99ecf72ed1f1ac7",
  "ce60c1041aa07a78", "e1e487c249d6054d",
]);

function findBannedTerms(text) {
  const h = (t) => crypto.createHash("sha256").update(t).digest("hex").slice(0, 16);
  const hitSet = new Set();
  const checkHash = (t) => { const d = h(t); if (BANNED_TERM_HASHES.has(d)) hitSet.add(d); };
  const raw = String(text).toLowerCase().match(/[a-z0-9]+(?:[.-][a-z0-9]+)*/g) || [];
  for (let i = 0; i < raw.length; i += 1) {
    checkHash(raw[i]);
    if (i + 1 < raw.length) checkHash(`${raw[i]} ${raw[i + 1]}`);
  }
  return [...hitSet];
}

// 1. Package contract untouched (zero site bloat)
{
  const pkg = JSON.parse(read("package.json"));
  const files = pkg.files || [];
  if (files.length !== 1 || files[0] !== "dist") {
    fail("package-files", `package.json#files must stay ["dist"], got ${JSON.stringify(files)}`);
  } else {
    pass("package-files", `["dist"] untouched`);
  }
  const py = read("pyproject.toml");
  if (!/py-modules\s*=\s*\[\s*"local_voice"\s*\]/.test(py)) {
    fail("pyproject", "pyproject.toml py-modules changed");
  } else {
    pass("pyproject", "py-modules = [\"local_voice\"] intact");
  }
  const gi = read(".gitignore");
  if (!/^\.site\/?$/m.test(gi)) {
    fail("gitignore", ".site/ must be listed in .gitignore");
  } else {
    pass("gitignore", ".site/ ignored");
  }
}

// 2. HTML metadata, headings, links, subpath hygiene, AEO markers
function checkHtml(rel, { requireHomeAeo = false } = {}) {
  const html = read(rel);
  if (!/^<!doctype html>/i.test(html.trim())) fail("html-doctype", `${rel} missing doctype`);
  if (!/<html\b[^>]*\blang="en"/i.test(html)) fail("html-lang", `${rel} missing lang="en"`);

  const titles = [...html.matchAll(/<title>([\s\S]*?)<\/title>/gi)].map((m) => m[1].trim());
  if (titles.length !== 1 || titles[0].length < 15 || titles[0].length > 90) {
    fail("html-title", `${rel} expected 1 title (15-90 chars), got ${titles.length} (${titles[0]?.length || 0})`);
  }
  const descs = [...html.matchAll(/<meta\s+name="description"\s+content="([^"]*)"/gi)].map((m) => m[1].trim());
  if (descs.length !== 1 || descs[0].length < 60 || descs[0].length > 200) {
    fail("html-desc", `${rel} expected 1 description (60-200 chars), got ${descs.length}`);
  }
  if (/user-scalable\s*=\s*no|maximum-scale\s*=\s*1(\.0+)?\b/i.test(html)) {
    fail("html-viewport", `${rel} disables viewport zoom`);
  }
  if (/\son[a-z]+\s*=\s*["']/i.test(html.replace(/<script[\s\S]*?<\/script>/gi, ""))) {
    fail("html-inline-handler", `${rel} contains inline on* handler`);
  }

  const stripped = html
    .replace(/<script[\s\S]*?<\/script>/gi, "")
    .replace(/<style[\s\S]*?<\/style>/gi, "")
    .replace(/<!--[\s\S]*?-->/g, "");

  const headings = [...stripped.matchAll(/<h([1-6])\b[^>]*>([\s\S]*?)<\/h\1>/gi)].map((m) => Number(m[1]));
  if (headings.filter((n) => n === 1).length !== 1) {
    fail("html-h1", `${rel} must contain exactly one <h1>`);
  }
  for (let i = 1; i < headings.length; i += 1) {
    if (headings[i] > headings[i - 1] + 1) {
      fail("html-headings", `${rel} skipped heading h${headings[i - 1]} -> h${headings[i]}`);
    }
  }

  for (const m of stripped.matchAll(/<(div|span)\b([^>]*\baria-label\s*=[^>]*)>/gi)) {
    if (!/\brole\s*=/i.test(m[2])) {
      fail("a11y-generic-label", `${rel} <${m[1]}> has aria-label without role`);
    }
  }

  for (const m of stripped.matchAll(/<a\b([^>]*\btarget="_blank"[^>]*)>/gi)) {
    if (!/\brel="[^"]*\b(noopener|noreferrer)\b[^"]*"/i.test(m[1])) {
      fail("link-rel", `${rel} target="_blank" missing rel="noopener"`);
    }
  }

  for (const m of stripped.matchAll(/\b(?:href|src)="(\/[^/][^"]*)"/gi)) {
    fail("subpath-ref", `${rel} uses root-relative ref "${m[1]}"`);
  }

  const ids = new Set([...stripped.matchAll(/\bid="([^"]+)"/g)].map((m) => m[1]));
  for (const m of stripped.matchAll(/\bhref="#([^"]+)"/g)) {
    if (m[1] && !ids.has(m[1])) {
      fail("fragment", `${rel} links to missing #${m[1]}`);
    }
  }

  if (requireHomeAeo) {
    if (!html.includes("<!-- AEO:JSONLD:START -->") || !html.includes("<!-- AEO:JSONLD:END -->")) {
      fail("aeo-markers", `${rel} missing AEO:JSONLD markers`);
    }
    const canon = html.match(/<link\s+rel="canonical"\s+href="([^"]+)"/i)?.[1];
    const ogUrl = html.match(/<meta\s+property="og:url"\s+content="([^"]+)"/i)?.[1];
    const ogImg = html.match(/<meta\s+property="og:image"\s+content="([^"]+)"/i)?.[1];
    if (canon !== CANONICAL || ogUrl !== CANONICAL) fail("seo-canonical", `canonical/og:url mismatch`);
    if (!ogImg || !ogImg.startsWith("https://")) fail("seo-og-image", `og:image must be absolute HTTPS`);
    const jsonld = html.match(/<!-- AEO:JSONLD:START -->[\s\S]*?<script[^>]*application\/ld\+json[^>]*>([\s\S]*?)<\/script>[\s\S]*?<!-- AEO:JSONLD:END -->/);
    if (!jsonld) {
      fail("seo-jsonld", "missing injected JSON-LD inside AEO markers");
    } else {
      const parsed = JSON.parse(jsonld[1]);
      const raw = JSON.stringify(parsed);
      for (const bad of ["aggregateRating", "ratingValue", "reviewCount", "downloadCount"]) {
        if (raw.includes(`"${bad}"`)) fail("seo-jsonld-fake", `fabricated key ${bad}`);
      }
    }
  }
  pass("html", `${rel} (${headings.length} headings)`);
}

checkHtml("site/index.html", { requireHomeAeo: true });
checkHtml("site/compare/index.html");

// 3. CSS token isolation, units, and DESIGN.md 1:1 parity
const css = read("site/styles.css");
const tokenStart = css.indexOf("/* --- TOKENS:START --- */");
const tokenEnd = css.indexOf("/* --- TOKENS:END --- */");
if (tokenStart < 0 || tokenEnd < 0 || tokenEnd <= tokenStart) {
  fail("css-token-markers", "site/styles.css missing TOKENS:START / TOKENS:END");
} else {
  const outside = (css.slice(0, tokenStart) + css.slice(tokenEnd)).replace(/\/\*[\s\S]*?\*\//g, "");
  const rawHex = [...outside.matchAll(/#[0-9a-fA-F]{3,8}\b/g)].map((m) => m[0]);
  if (rawHex.length > 0) fail("css-raw-hex", `raw hex outside token block: ${[...new Set(rawHex)].join(", ")}`);
  else pass("css-raw-hex", "0 raw hex outside token blocks");
}
const cssNoComments = css.replace(/\/\*[\s\S]*?\*\//g, "");
if (/\b100vw\b/.test(cssNoComments)) fail("css-100vw", "uses 100vw");
if (/\b\d+vh\b/.test(cssNoComments)) fail("css-vh", "uses bare vh instead of svh/dvh");
if (/transition\s*:\s*all\b/.test(cssNoComments)) fail("css-transition-all", "uses transition: all");
if (!/text-rendering:\s*geometricPrecision/.test(cssNoComments)) fail("css-inter-fix", "missing geometricPrecision fix");
pass("css-units", "no 100vw, bare vh, or transition: all");

{
  const designMd = read("DESIGN.md");
  const fm = designMd.match(/^---\n([\s\S]*?)\n---/)?.[1];
  if (!fm) {
    fail("design-md", "DESIGN.md missing YAML frontmatter");
  } else {
    const mdTokens = new Map();
    for (const line of fm.split("\n")) {
      const m = line.match(/^\s{4}([a-z0-9-]+):\s*("(?:[^"\\]|\\.)*")\s*$/);
      if (m) mdTokens.set(m[1], JSON.parse(m[2]).replace(/\s+/g, " ").trim());
    }
    const rootBlock = css.slice(tokenStart, tokenEnd).match(/:root\s*\{([\s\S]*?)\}/)?.[1] || "";
    const cssTokens = new Map();
    for (const m of rootBlock.matchAll(/--([a-z0-9-]+):\s*([^;]+);/g)) {
      cssTokens.set(m[1], m[2].replace(/\s+/g, " ").trim());
    }
    let mismatches = 0;
    for (const [k, v] of cssTokens) {
      if (mdTokens.get(k) !== v) {
        fail("design-md-parity", `--${k} mismatch (DESIGN.md="${mdTokens.get(k)}" vs CSS="${v}")`);
        mismatches += 1;
      }
    }
    for (const k of mdTokens.keys()) {
      if (!cssTokens.has(k)) {
        fail("design-md-parity", `stale token in DESIGN.md: --${k}`);
        mismatches += 1;
      }
    }
    if (mismatches === 0) pass("design-md-parity", `${cssTokens.size} tokens matched 1:1`);
  }
}

// 4. The static page must include both scenes, without a shader dependency.
{
  const home = read("site/index.html");
  for (const attr of ["data-hero", "data-hero-scene", "data-paper", "data-beat", 'id="footer-stage"']) {
    const matches = home.split(/\s+|>/).filter((token) => token === attr);
    if (matches.length !== 1) fail("scene", `expected exactly one ${attr}`);
  }
  const factsBlock = home.match(/<ul\b[^>]*\bid="facts"[^>]*>([\s\S]*?)<\/ul>/i)?.[1] || "";
  const factItems = [...factsBlock.matchAll(/<li\b/gi)].length;
  if (factItems !== 4) fail("facts", `expected exactly 4 items in #facts, got ${factItems}`);
  else pass("facts", "4 items in #facts");
  if (fs.readdirSync(SITE).some((file) => /shader\.js$/.test(file)) || /shader\.js/.test(home + read("site/app.js"))) {
    fail("scene", "remove obsolete shader assets and references");
  } else pass("scene", "static hero, paper and footer, no shaders");
}

// 5. Public hygiene scan across published files
const pubFiles = [
  "site/index.html", "site/styles.css", "site/app.js", "site/family-motion.js", "site/track.js",
  "site/index.md", "site/setup.md", "site/llms.txt", "site/llms-full.txt", "site/robots.txt", "site/sitemap.xml",
  "site/compare/index.html", "site/compare/index.md", "DESIGN.md", "CONTRIBUTING.md", "README.md",
];
for (const rel of pubFiles) {
  const txt = read(rel);
  if (/\/(?:home|Users)\/[A-Za-z0-9_.-]+/.test(txt) || /\/google\/src\//.test(txt)) {
    fail("hygiene-path", `${rel} contains local/internal filesystem path`);
  }
  const hits = findBannedTerms(txt);
  if (hits.length > 0) {
    fail("hygiene-term", `${rel} matched banned term hash(es): ${hits.join(",")}`);
  }
}
pass("hygiene", `${pubFiles.length} published files clean`);

// 6. Self-hosted fonts & zero external font CDNs
for (const f of ["InstrumentSans-wdth-wght-latin.woff2", "FragmentMono-latin.woff2", "OFL-InstrumentSans.txt", "OFL-FragmentMono.txt"]) {
  if (!fs.existsSync(path.join(SITE, "fonts", f))) fail("fonts", `missing site/fonts/${f}`);
}
if (/fonts\.googleapis\.com|fonts\.gstatic\.com|cdn\.jsdelivr\.net|unpkg\.com/i.test(read("site/index.html") + css)) {
  fail("no-cdn", "external font or asset CDN detected");
} else {
  pass("fonts", "self-hosted SIL OFL 1.1 WOFF2, zero external CDNs");
}

for (const n of notes) console.log(n);
if (failures.length > 0) {
  console.error("\nFAILURES:");
  for (const f of failures) console.error(`  FAIL  ${f}`);
  process.exit(1);
}
console.log(`\nSTATIC CHECK PASS (${notes.length} checks, 0 failures)`);
