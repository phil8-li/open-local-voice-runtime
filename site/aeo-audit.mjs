#!/usr/bin/env node
// Zero-dependency SEO & AEO auditor for Open Local Voice Runtime.
// Usage:
//   node site/aeo-audit.mjs
//   node site/aeo-audit.mjs --base-url https://phil8-li.github.io/open-local-voice-runtime/

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, "..");
const SITE = HERE;
const E = JSON.parse(fs.readFileSync(path.join(SITE, "entity.json"), "utf8"));
const BASE = E.url.replace(/\/+$/, "") + "/";

const args = process.argv.slice(2);
const baseIdx = args.indexOf("--base-url");
const LIVE_URL = baseIdx >= 0 && args[baseIdx + 1] ? args[baseIdx + 1].replace(/\/+$/, "") + "/" : null;

const REQUIRED_BOTS = [
  "*", "Googlebot", "Google-Extended", "OAI-SearchBot", "GPTBot", "ChatGPT-User",
  "ClaudeBot", "Claude-SearchBot", "Claude-User", "PerplexityBot", "Perplexity-User",
  "Applebot", "Applebot-Extended", "bingbot",
];

let passed = 0;
let failed = 0;
function check(label, ok, detail = "") {
  if (ok) {
    passed += 1;
    console.log(`PASS  ${label}${detail ? ` (${detail})` : ""}`);
  } else {
    failed += 1;
    console.error(`FAIL  ${label}${detail ? ` (${detail})` : ""}`);
  }
}

const readSite = (rel) => fs.readFileSync(path.join(SITE, rel), "utf8");

// 1. First 60 words of <main> establish entity identity
{
  const html = readSite("index.html");
  const main = html.match(/<main\b[^>]*>([\s\S]*?)<\/main>/i)?.[1] || "";
  const text = main
    .replace(/<script[\s\S]*?<\/script>/gi, " ")
    .replace(/<svg[\s\S]*?<\/svg>/gi, " ")
    .replace(/<[^>]+>/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  const first60 = text.split(" ").slice(0, 60).join(" ");
  check("home-first-60-brand", first60.includes(E.name), E.name);
  check("home-first-60-author", first60.includes(E.owner.name) && first60.includes(E.owner.alternateName) && first60.includes(E.owner.handle), "author + alternate + handle");
  check("home-first-60-license", /\bMIT\b/.test(first60), "MIT license");
  check("home-first-60-category", /offline speech-to-text/i.test(first60), "category");
}

// 2. JSON-LD validation on Home and Compare (1:1 FAQ parity)
{
  const homeHtml = readSite("index.html");
  const blocks = [...homeHtml.matchAll(/<script\s+type="application\/ld\+json">([\s\S]*?)<\/script>/gi)];
  check("home-jsonld-present", blocks.length === 1, `${blocks.length} block`);
  if (blocks.length === 1) {
    const parsed = JSON.parse(blocks[0][1]);
    const graph = parsed["@graph"] || [];
    const byType = (t) => graph.find((n) => n["@type"] === t);
    const types = new Set(graph.map((n) => n["@type"]));
    check("home-jsonld-types", types.has("Person") && types.has("WebSite") && types.has("SoftwareApplication") && types.has("SoftwareSourceCode") && types.has("WebPage"), [...types].join(", "));
    const person = byType("Person");
    check("home-person-entity", person?.name === E.owner.name && person?.alternateName === E.owner.alternateName && person?.url === E.owner.url && JSON.stringify(person?.sameAs) === JSON.stringify(E.owner.sameAs), person?.url || "missing");
    check("home-software-version", byType("SoftwareApplication")?.softwareVersion === E.softwareVersion && byType("SoftwareSourceCode")?.version === E.softwareVersion && !("softwareVersion" in (byType("SoftwareSourceCode") || {})), E.softwareVersion);
    check("home-webpage-date", byType("WebPage")?.dateModified === E.updatedDate, byType("WebPage")?.dateModified || "missing");
    check("home-no-hidden-faq", !types.has("FAQPage"), "no hidden FAQPage on home");
  }

  const cmpHtml = readSite("compare/index.html");
  check("compare-meta-tags", cmpHtml.includes('name="twitter:image:alt"') && cmpHtml.includes('rel="alternate" type="text/plain" href="../llms.txt"') && cmpHtml.includes('property="og:site_name"'), "twitter:image:alt + llms.txt alternate + og:site_name");
  const cmpBlocks = [...cmpHtml.matchAll(/<script\s+type="application\/ld\+json">([\s\S]*?)<\/script>/gi)];
  check("compare-jsonld-present", cmpBlocks.length === 1, `${cmpBlocks.length} block`);
  if (cmpBlocks.length === 1) {
    const parsed = JSON.parse(cmpBlocks[0][1]);
    const graph = parsed["@graph"] || [];
    const types = new Set(graph.map((n) => n["@type"]));
    check("compare-jsonld-types", types.has("Person") && types.has("WebSite") && types.has("SoftwareApplication") && types.has("SoftwareSourceCode") && types.has("WebPage") && types.has("BreadcrumbList") && types.has("FAQPage"), [...types].join(", "));
    const faqNode = graph.find((n) => n["@type"] === "FAQPage");
    const qCount = faqNode?.mainEntity?.length || 0;
    const h3Count = [...cmpHtml.matchAll(/<article class="faq-item"><h3>([\s\S]*?)<\/h3>/g)].length;
    check("compare-faq-1to1", qCount >= 10 && qCount === h3Count, `${qCount} visible == ${h3Count} JSON-LD`);
  }
}

// 3. robots.txt & sitemap.xml
{
  const robots = readSite("robots.txt");
  const missingBots = REQUIRED_BOTS.filter((b) => !robots.includes(`User-agent: ${b}`));
  check("robots-bots", missingBots.length === 0, missingBots.length ? `missing ${missingBots.join(",")}` : `${REQUIRED_BOTS.length} bots allowed`);
  check("robots-sitemap", robots.includes(`Sitemap: ${BASE}sitemap.xml`), `${BASE}sitemap.xml`);

  const sitemap = readSite("sitemap.xml");
  for (const loc of [BASE, E.compareUrl, `${BASE}index.md`, `${BASE}setup.md`, `${BASE}llms.txt`, `${BASE}llms-full.txt`, `${BASE}compare/index.md`]) {
    check(`sitemap-has-${loc.replace(BASE, "/")}`, sitemap.includes(`<loc>${loc}</loc>`));
  }
}

// 4. Markdown & llms.txt surfaces + README/install SHA consistency
{
  const indexMd = readSite("index.md");
  const setupMd = readSite("setup.md");
  const llms = readSite("llms.txt");
  const llmsFull = readSite("llms-full.txt");
  const readme = fs.readFileSync(path.join(ROOT, "README.md"), "utf8");
  const indexHtml = readSite("index.html");

  check("index-md-nonempty", indexMd.length > 1000 && indexMd.includes(E.name), `${indexMd.length} chars`);
  check("setup-md-nonempty", setupMd.length > 1000 && setupMd.includes(E.downloadUrl), `${setupMd.length} chars`);
  check("llms-txt-links", llms.includes("setup.md") && llms.includes("index.md") && llms.includes("compare/index.md") && llms.includes("llms-full.txt") && llms.includes(E.softwareVersion) && llms.includes(`npm install ${E.downloadUrl}`), `${llms.length} chars`);
  check("readme-version", readme.includes(E.softwareVersion), E.softwareVersion);
  check("llms-full-combined", llmsFull.includes(`# ${E.name}`) && llmsFull.includes("Setup Runbook") && llmsFull.includes("## Frequently asked questions"), `${llmsFull.length} chars`);
  check("pin-sha-consistent",
    indexHtml.includes(E.pinnedSha.slice(0, 20)) &&
    indexMd.includes(E.pinnedSha) &&
    setupMd.includes(E.pinnedSha) &&
    llms.includes(E.pinnedSha) &&
    readme.includes(E.pinnedSha),
    E.pinnedSha.slice(0, 12));
  check("readme-links-landing", readme.includes(BASE) && readme.includes("setup.md") && readme.includes("llms.txt"), "README links live site + AEO docs");
}

// 5. Optional live HTTP 200 verification (--base-url)
if (LIVE_URL) {
  const routes = [
    "",
    "compare/",
    "index.md",
    "setup.md",
    "llms.txt",
    "llms-full.txt",
    "favicon.ico",
    "compare/index.md",
    "robots.txt",
    "sitemap.xml",
    "og.jpg",
    "dist/index.js",
  ];
  for (const r of routes) {
    const url = LIVE_URL + r;
    try {
      const resp = await fetch(url, { redirect: "follow" });
      const ct = resp.headers.get("content-type") || "";
      const body = await resp.arrayBuffer();
      check(`live-${r || "/"}`, resp.status === 200 && body.byteLength > 0, `HTTP ${resp.status}, ${body.byteLength} B, ${ct}`);
    } catch (err) {
      check(`live-${r || "/"}`, false, String(err));
    }
  }
}

console.log(`\nAEO AUDIT: ${passed} passed, ${failed} failed`);
if (failed > 0) process.exit(1);
