#!/usr/bin/env node
// Stages an allowlisted GitHub Pages publish directory (default: .site/)
// containing static landing assets, generated AEO files, .nojekyll, and dist/.
// Keeps package.json#files and pyproject.toml completely untouched.
//
// Usage:
//   node site/stage.mjs
//   node site/stage.mjs /tmp/stage-open-local-voice-runtime

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, "..");
const SITE_DIR = path.join(ROOT, "site");
const DIST_DIR = path.join(ROOT, "dist");
const TARGET = path.resolve(process.argv[2] || path.join(ROOT, ".site"));

const ALLOWLIST_FILES = [
  "index.html",
  "styles.css",
  "app.js",
  "family-shader.js",
  "shader.js",
  "track.js",
  "favicon.ico",
  "favicon.svg",
  "index.md",
  "setup.md",
  "llms.txt",
  "llms-full.txt",
  "robots.txt",
  "sitemap.xml",
];

const OPTIONAL_FILES = [
  "og.jpg",
];

const ALLOWLIST_DIRS = [
  "fonts",
  "compare",
];

fs.rmSync(TARGET, { recursive: true, force: true });
fs.mkdirSync(TARGET, { recursive: true });

for (const file of ALLOWLIST_FILES) {
  const src = path.join(SITE_DIR, file);
  if (!fs.existsSync(src)) {
    console.error(`Missing required site file: site/${file}`);
    process.exit(1);
  }
  fs.copyFileSync(src, path.join(TARGET, file));
}

for (const file of OPTIONAL_FILES) {
  const src = path.join(SITE_DIR, file);
  if (fs.existsSync(src)) {
    fs.copyFileSync(src, path.join(TARGET, file));
  }
}

for (const dir of ALLOWLIST_DIRS) {
  const src = path.join(SITE_DIR, dir);
  if (!fs.existsSync(src)) {
    console.error(`Missing required site directory: site/${dir}`);
    process.exit(1);
  }
  fs.cpSync(src, path.join(TARGET, dir), { recursive: true });
}

if (!fs.existsSync(path.join(DIST_DIR, "index.js"))) {
  console.error("Missing compiled dist/index.js — run `npm run build` first.");
  process.exit(1);
}
fs.cpSync(DIST_DIR, path.join(TARGET, "dist"), { recursive: true });
fs.writeFileSync(path.join(TARGET, ".nojekyll"), "");

console.log(`Staged Pages output to ${TARGET}`);
