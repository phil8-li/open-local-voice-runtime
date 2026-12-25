// Open Local Voice Runtime — Landing Page Runtime (MIT License).
// Powers the Hero monitor, #demo Session/Isolation Lab, WAV/PCM validator,
// English WER & Chinese CER diff calculator, and Footer specimen directly
// from ./dist/index.js with zero build step and zero external dependencies.

import { mountShader } from "./family-shader.js";
import { FOOTER_VU_SPOTLIGHT_FRAG, HERO_ACOUSTIC_SLATS_FRAG } from "./shader.js";

const reducedMq = window.matchMedia("(prefers-reduced-motion: reduce)");
const stackedFooterMq = window.matchMedia("(max-width: 1120px)");
const liveStatus = document.getElementById("live-status");

function announce(message) {
  if (!liveStatus) return;
  liveStatus.textContent = "";
  requestAnimationFrame(() => {
    liveStatus.textContent = message;
  });
}

function readToken(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function isLightTheme() {
  return document.documentElement.getAttribute("data-theme") === "light";
}

function activePalette() {
  const light = isLightTheme();
  return {
    colorA: readToken("--accent-fill"),
    colorB: readToken("--accent"),
    bg: readToken("--bg"),
    isDark: !light,
    intensity: light ? 0.42 : 0.48,
  };
}

// ---------- Keyboard Tab instant scroll ----------
window.addEventListener("keydown", (event) => {
  if (event.key === "Tab") document.documentElement.style.scrollBehavior = "auto";
}, { passive: true });

const restoreSmooth = () => {
  if (!reducedMq.matches) document.documentElement.style.scrollBehavior = "";
};
window.addEventListener("pointerdown", restoreSmooth, { passive: true });
window.addEventListener("wheel", restoreSmooth, { passive: true });

// ---------- WebGL Shaders (Hero immediate, Footer deferred) ----------
const initPal = activePalette();
const heroShader = mountShader({
  host: document.getElementById("hero-shader"),
  fragment: HERO_ACOUSTIC_SLATS_FRAG,
  ...initPal,
  angle: 0.14,
  defer: false,
  stillTime: 5.2,
  pointerTarget: document.getElementById("top"),
});

const footerShader = mountShader({
  host: document.getElementById("footer-shader"),
  fragment: FOOTER_VU_SPOTLIGHT_FRAG,
  ...initPal,
  intensity: initPal.isDark ? 0.56 : 0.44,
  mode: 0,
  angle: 0.16,
  defer: true,
  stillTime: 7.4,
  pointerTarget: document.getElementById("footer"),
});

function syncShaderPalettes() {
  const p = activePalette();
  heroShader.setPalette(p);
  footerShader.setPalette({ ...p, intensity: p.isDark ? 0.56 : 0.44 });
}

// Synchronized hero load gate (fail-open cap 420 ms)
const fontsReady = document.fonts ? document.fonts.ready.catch(() => {}) : Promise.resolve();
const capReady = new Promise((resolve) => setTimeout(resolve, 420));
Promise.race([Promise.all([fontsReady, heroShader.ready]), capReady]).then(() => {
  document.documentElement.classList.add("hero-ready");
});

// ---------- Theme Toggle (Dark default <-> Warm Studio Light) ----------
const themeToggle = document.getElementById("theme-toggle");
function syncThemeMeta() {
  const light = isLightTheme();
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", readToken("--bg"));
  if (themeToggle) {
    themeToggle.setAttribute("aria-pressed", light ? "true" : "false");
    themeToggle.setAttribute("aria-label", light ? "Switch to dark theme" : "Switch to light theme");
  }
}
syncThemeMeta();

if (themeToggle) {
  themeToggle.addEventListener("click", () => {
    const root = document.documentElement;
    root.classList.add("theme-switching");
    const nextLight = !isLightTheme();
    if (nextLight) root.setAttribute("data-theme", "light");
    else root.removeAttribute("data-theme");
    try {
      localStorage.setItem("olvr-theme", nextLight ? "light" : "dark");
    } catch {}
    syncThemeMeta();
    syncShaderPalettes();
    drawWavCanvas();
    drawFooterWave();
    requestAnimationFrame(() => root.classList.remove("theme-switching"));
    announce(nextLight ? "Switched to light theme." : "Switched to dark theme.");
  });
}

// ---------- Post-Hero Sticky Nav (hidden + inert over Hero & Footer) ----------
const nav = document.getElementById("site-nav");
const heroEl = document.getElementById("top");
const footerEl = document.getElementById("footer");
const heroTitle = document.getElementById("hero-title");
const navHome = document.getElementById("nav-home");

let navShown = false;
function updateNav() {
  if (!nav || !heroEl || !footerEl) return;
  const heroBottom = heroEl.getBoundingClientRect().bottom;
  const footerTop = footerEl.getBoundingClientRect().top;
  const pastHero = navShown ? heroBottom <= 140 : heroBottom <= 108;
  const beforeFooter = footerTop > 64;
  const next = pastHero && beforeFooter;
  if (next !== navShown) {
    navShown = next;
    nav.dataset.visible = next ? "true" : "false";
    nav.inert = !next;
  }
}

if (navHome && heroTitle) {
  navHome.addEventListener("click", (event) => {
    event.preventDefault();
    window.scrollTo({ top: 0, behavior: reducedMq.matches ? "auto" : "smooth" });
    heroTitle.setAttribute("tabindex", "-1");
    heroTitle.focus({ preventScroll: true });
  });
}

// ---------- Fail-Open Scroll Reveals ----------
const reveals = [...document.querySelectorAll(".reveal")];
if ("IntersectionObserver" in window && !reducedMq.matches) {
  const revIo = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (entry.isIntersecting) {
        entry.target.classList.add("is-visible");
        revIo.unobserve(entry.target);
      }
    }
  }, { threshold: 0.05 });
  for (const el of reveals) revIo.observe(el);
  // 2500 ms fail-open guarantee
  setTimeout(() => {
    for (const el of reveals) el.classList.add("is-visible");
  }, 2500);
} else {
  for (const el of reveals) el.classList.add("is-visible");
}

// ---------- Hero Cycling Typographic Pill ----------
const PHRASES = ["local dictation", "WAV streams", "PCM sessions", "WER & CER"];
const tokenBtn = document.getElementById("hero-token");
const tokenLabel = document.getElementById("hero-token-label");
const tokenPause = document.getElementById("token-pause");

if (tokenBtn && tokenLabel) {
  let phraseIndex = 0;
  let userPaused = false;
  let hoverPaused = false;
  let heroVisible = true;
  let cycleTimer = 0;
  let swapTimer = 0;

  function measurePhraseWidth(text) {
    const probe = document.createElement("span");
    const cs = getComputedStyle(tokenBtn);
    probe.style.cssText = "position:fixed;top:-9999px;left:-9999px;visibility:hidden;pointer-events:none;display:inline-flex;align-items:center;box-sizing:border-box;white-space:nowrap;border-style:solid;";
    for (const prop of [
      "fontFamily", "fontSize", "fontWeight", "fontStyle", "fontFeatureSettings",
      "letterSpacing", "lineHeight", "paddingTop", "paddingRight", "paddingBottom",
      "paddingLeft", "borderLeftWidth", "borderRightWidth", "borderTopWidth", "borderBottomWidth",
    ]) {
      probe.style[prop] = cs[prop];
    }
    probe.textContent = text;
    document.body.appendChild(probe);
    const w = Math.ceil(Math.max(probe.getBoundingClientRect().width, probe.scrollWidth));
    probe.remove();
    return w > 40 ? w + 2 : 0;
  }

  function syncTokenWidth(text, immediate) {
    const w = measurePhraseWidth(text);
    if (!w) {
      tokenBtn.style.width = "";
      return;
    }
    if (immediate) {
      const prev = tokenBtn.style.transition;
      tokenBtn.style.transition = "none";
      tokenBtn.style.width = `${w}px`;
      void tokenBtn.offsetWidth;
      tokenBtn.style.transition = prev;
    } else {
      tokenBtn.style.width = `${w}px`;
    }
  }

  function setPhrase(nextIndex) {
    phraseIndex = (nextIndex + PHRASES.length) % PHRASES.length;
    const nextText = PHRASES[phraseIndex];
    clearTimeout(swapTimer);
    if (reducedMq.matches) {
      tokenLabel.textContent = nextText;
      tokenBtn.style.width = "";
      return;
    }
    syncTokenWidth(nextText, false);
    tokenBtn.classList.add("is-swapping");
    swapTimer = setTimeout(() => {
      tokenLabel.textContent = nextText;
      tokenBtn.classList.remove("is-swapping");
    }, 150);
  }

  function scheduleCycle() {
    clearTimeout(cycleTimer);
    if (reducedMq.matches || userPaused || hoverPaused || !heroVisible || document.hidden) return;
    cycleTimer = setTimeout(() => {
      setPhrase(phraseIndex + 1);
      scheduleCycle();
    }, 3900);
  }

  fontsReady.then(() => {
    if (!reducedMq.matches) syncTokenWidth(PHRASES[phraseIndex], true);
    scheduleCycle();
  });

  window.addEventListener("resize", () => {
    if (!reducedMq.matches) syncTokenWidth(PHRASES[phraseIndex], true);
    else tokenBtn.style.width = "";
  }, { passive: true });

  tokenBtn.addEventListener("click", () => { setPhrase(phraseIndex + 1); scheduleCycle(); });
  tokenBtn.addEventListener("pointerenter", () => { hoverPaused = true; clearTimeout(cycleTimer); });
  tokenBtn.addEventListener("pointerleave", () => { hoverPaused = false; scheduleCycle(); });
  tokenBtn.addEventListener("focus", () => { hoverPaused = true; clearTimeout(cycleTimer); });
  tokenBtn.addEventListener("blur", () => { hoverPaused = false; scheduleCycle(); });

  if (tokenPause) {
    tokenPause.addEventListener("click", () => {
      userPaused = !userPaused;
      tokenPause.setAttribute("aria-pressed", userPaused ? "true" : "false");
      tokenPause.setAttribute("aria-label", userPaused ? "Play cycling headline phrases" : "Pause cycling headline phrases");
      announce(userPaused ? "Headline phrase cycling paused." : "Headline phrase cycling resumed.");
      scheduleCycle();
    });
  }

  document.addEventListener("visibilitychange", scheduleCycle);
  reducedMq.addEventListener("change", () => {
    if (reducedMq.matches) {
      clearTimeout(cycleTimer);
      tokenBtn.style.width = "";
    } else {
      syncTokenWidth(PHRASES[phraseIndex], true);
      scheduleCycle();
    }
  });

  if (heroEl && "IntersectionObserver" in window) {
    new IntersectionObserver((entries) => {
      heroVisible = Boolean(entries[0]?.isIntersecting);
      scheduleCycle();
    }, { threshold: 0.1 }).observe(heroEl);
  }
}

// ---------- Tab Switcher (#demo) ----------
const labTabs = [...document.querySelectorAll('#lab-switcher [role="tab"]')];
const labPill = document.getElementById("lab-pill");

function positionLabPill(activeTab) {
  if (!labPill || !activeTab) return;
  const rail = activeTab.parentElement;
  if (!rail) return;
  const railRect = rail.getBoundingClientRect();
  const tabRect = activeTab.getBoundingClientRect();
  labPill.style.width = `${tabRect.width}px`;
  labPill.style.transform = `translateX(${tabRect.left - railRect.left}px)`;
}

function activateTab(targetTab, focusIt = false) {
  for (const tab of labTabs) {
    const selected = tab === targetTab;
    tab.setAttribute("aria-selected", selected ? "true" : "false");
    tab.setAttribute("tabindex", selected ? "0" : "-1");
    const panel = document.getElementById(tab.getAttribute("aria-controls") || "");
    if (panel) panel.hidden = !selected;
  }
  positionLabPill(targetTab);
  if (targetTab.id === "tab-wav") requestAnimationFrame(drawWavCanvas);
  if (focusIt) targetTab.focus();
}

for (const tab of labTabs) {
  tab.addEventListener("click", () => activateTab(tab));
  tab.addEventListener("keydown", (event) => {
    const idx = labTabs.indexOf(tab);
    if (event.key === "ArrowRight") {
      event.preventDefault();
      activateTab(labTabs[(idx + 1) % labTabs.length], true);
    } else if (event.key === "ArrowLeft") {
      event.preventDefault();
      activateTab(labTabs[(idx - 1 + labTabs.length) % labTabs.length], true);
    }
  });
}

fontsReady.then(() => {
  const current = labTabs.find((t) => t.getAttribute("aria-selected") === "true") || labTabs[0];
  positionLabPill(current);
});
window.addEventListener("resize", () => {
  const current = labTabs.find((t) => t.getAttribute("aria-selected") === "true") || labTabs[0];
  positionLabPill(current);
  drawWavCanvas();
  drawFooterWave();
}, { passive: true });

// ---------- Copy Buttons (#start) ----------
for (const btn of document.querySelectorAll("[data-copy]")) {
  btn.addEventListener("click", async () => {
    const text = btn.getAttribute("data-copy") || "";
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.cssText = "position:fixed;opacity:0;";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    btn.classList.add("is-copied");
    announce("Command copied to clipboard.");
    setTimeout(() => btn.classList.remove("is-copied"), 1800);
  });
}

// ---------- Load Real Runtime from ./dist/index.js (Fail-Open) ----------
let runtime = null;
const runtimeAlert = document.getElementById("runtime-alert");
const runtimeAlertText = document.getElementById("runtime-alert-text");
const runtimeRetry = document.getElementById("runtime-retry");

async function loadRuntime() {
  try {
    runtime = await import("./dist/index.js");
    if (runtimeAlert) runtimeAlert.hidden = true;
    initHeroMonitor();
    initSessionLab();
    initFooterSpecimen();
  } catch (err) {
    if (runtimeAlert) {
      runtimeAlert.hidden = false;
      if (runtimeAlertText) {
        runtimeAlertText.textContent = `Could not load ./dist/index.js (${err?.message || "module error"}). Retry or read index.md.`;
      }
    }
  }
}

if (runtimeRetry) {
  runtimeRetry.addEventListener("click", () => loadRuntime());
}

// ---------- 1. Hero Interactive Isolation Monitor (Real createRecordingRouter) ----------
function initHeroMonitor() {
  if (!runtime) return;
  const { createRecordingRouter } = runtime;
  let router = createRecordingRouter({ maxRecordings: 8, maxBufferedEvents: 32 });
  let recCounter = 1;
  let activeId = "rec-A";
  let activeSession = router.register(activeId);
  let activeSeg = 1;
  let activeRev = 0;
  let draftParts = [];

  const recIdEl = document.getElementById("hc-rec-id");
  const verdictEl = document.getElementById("hc-verdict");
  const transcriptEl = document.getElementById("hc-transcript");
  const wireEl = document.getElementById("hc-wire");
  const vuBars = [...document.querySelectorAll("#hc-vu-strip .hc-vu-bar")];
  const stActive = document.getElementById("hc-stat-active");
  const stRouted = document.getElementById("hc-stat-routed");
  const stMismatch = document.getElementById("hc-stat-mismatch");
  const stTerm = document.getElementById("hc-stat-term");

  const HERO_PHRASES = [
    ["Go forward", "Go forward ten", "Go forward ten meters."],
    ["Check PCM", "Check PCM framing", "Check PCM framing at 16 kHz."],
    ["Start clean", "Start clean second", "Start clean second recording."],
  ];

  function pulseVu(energy = 1) {
    vuBars.forEach((bar, i) => {
      const h = Math.max(14, Math.min(96, Math.round(24 + Math.abs(Math.sin(i * 0.72 + activeRev * 1.4 + recCounter)) * 66 * energy)));
      bar.style.height = `${h}%`;
    });
  }

  function renderHero(wireMsg, tone = "ok") {
    const s = router.stats();
    if (recIdEl) recIdEl.textContent = activeId;
    if (stActive) stActive.textContent = String(s.activeRecordings);
    if (stRouted) stRouted.textContent = String(s.routedEvents);
    if (stMismatch) stMismatch.textContent = String(s.rejections["recording-mismatch"]);
    if (stTerm) stTerm.textContent = String(s.terminated);
    if (wireEl) {
      wireEl.textContent = wireMsg;
      wireEl.dataset.tone = tone;
    }
    if (verdictEl) {
      verdictEl.textContent = tone === "guard"
        ? `dropped rec-A (${s.rejections["recording-mismatch"]})`
        : "0 cross-talk";
      verdictEl.dataset.tone = tone;
    }
    if (transcriptEl) {
      transcriptEl.replaceChildren();
      if (draftParts.length === 0) {
        const span = document.createElement("span");
        span.className = "is-prov";
        span.textContent = `Listening on ${activeId}...`;
        transcriptEl.appendChild(span);
      } else {
        for (const item of draftParts) {
          const span = document.createElement("span");
          if (!item.isFinal) span.className = "is-prov";
          span.textContent = `${item.text} `;
          transcriptEl.appendChild(span);
        }
      }
    }
  }

  // Seed realistic initial state: rec-A cancelled, rec-B locked, late rec-A dropped!
  router.push(JSON.stringify({ type: "ready", recordingId: "rec-A" }));
  router.push(JSON.stringify({ type: "transcript", recordingId: "rec-A", segmentId: "s1", revision: 0, text: "Cancel this draft", isFinal: false }));
  activeSession.cancel("user-restarted");

  recCounter = 2;
  activeId = "rec-B";
  activeSession = router.register(activeId);
  router.push(JSON.stringify({ type: "ready", recordingId: activeId }));
  router.push(JSON.stringify({ type: "transcript", recordingId: activeId, segmentId: "s1", revision: 0, text: "Go forward ten", isFinal: false }));
  router.push(JSON.stringify({ type: "transcript", recordingId: activeId, segmentId: "s1", revision: 1, text: "Go forward ten meters.", isFinal: true }));
  const drained = activeSession.drainEvents();
  const last = drained[drained.length - 1];
  if (last) draftParts = [{ segmentId: last.segmentId, text: last.text, isFinal: last.isFinal }];
  activeSeg = 2;
  activeRev = 0;

  const initLate = router.push(JSON.stringify({
    type: "transcript",
    recordingId: "rec-A",
    segmentId: "s1",
    revision: 1,
    text: "OLD FINAL FROM REC-A",
    isFinal: true,
  }));
  renderHero(`router.push({ recordingId: "rec-A", isFinal: true }) -> ${initLate.status} ("${initLate.reason}")`, "guard");

  document.getElementById("hc-btn-stream")?.addEventListener("click", () => {
    const seq = HERO_PHRASES[(activeSeg - 1) % HERO_PHRASES.length];
    const step = activeRev % seq.length;
    const isFinal = step === seq.length - 1;
    const segId = `s${activeSeg}`;
    const res = router.push(JSON.stringify({
      type: "transcript",
      recordingId: activeId,
      segmentId: segId,
      revision: activeRev,
      text: seq[step],
      isFinal,
    }));
    const events = activeSession.drainEvents();
    for (const ev of events) {
      const existing = draftParts.find((p) => p.segmentId === ev.segmentId);
      if (existing) {
        existing.text = ev.text;
        existing.isFinal = ev.isFinal;
      } else {
        draftParts.push({ segmentId: ev.segmentId, text: ev.text, isFinal: ev.isFinal });
        if (draftParts.length > 2) draftParts.shift();
      }
    }
    activeRev += 1;
    if (isFinal) {
      activeSeg += 1;
      activeRev = 0;
    }
    pulseVu(isFinal ? 0.95 : 0.72);
    renderHero(`router.push({ recordingId: "${activeId}", segmentId: "${segId}", isFinal: ${isFinal} }) -> { status: "${res.status}" }`, "ok");
  });

  document.getElementById("hc-btn-switch")?.addEventListener("click", () => {
    const prevId = activeId;
    activeSession.cancel("restarted");
    recCounter += 1;
    const suffix = String.fromCharCode(65 + ((recCounter - 1) % 26));
    activeId = `rec-${suffix}${recCounter > 26 ? recCounter : ""}`;
    activeSession = router.register(activeId);
    router.push(JSON.stringify({ type: "ready", recordingId: activeId }));
    draftParts = [];
    activeSeg = 1;
    activeRev = 0;
    pulseVu(0.35);
    renderHero(`cancel("${prevId}") -> register("${activeId}") | previous handle released`, "ok");
    announce(`Cancelled ${prevId} and started ${activeId}.`);
  });

  document.getElementById("hc-btn-late")?.addEventListener("click", () => {
    const res = router.push(JSON.stringify({
      type: "transcript",
      recordingId: "rec-A",
      segmentId: "s99",
      revision: 9,
      text: "LATE CONTAMINATION FROM REC-A",
      isFinal: true,
    }));
    pulseVu(0.5);
    renderHero(`router.push({ recordingId: "rec-A", isFinal: true }) -> ${res.status} ("${res.reason}")`, "guard");
    announce(`Late final from rec-A dropped with reason ${res.reason}.`);
  });
}

// ---------- 2. Full #demo Session & Isolation Simulator (Real ./dist/index.js) ----------
function initSessionLab() {
  if (!runtime) return;
  const { createRecordingRouter, parseVoiceStreamEvent } = runtime;

  const activeBadge = document.getElementById("lab-active-badge");
  const releaseBadge = document.getElementById("lab-release-badge");
  const draftSurface = document.getElementById("lab-draft-surface");
  const ledgerEl = document.getElementById("lab-ledger");
  const stAccepted = document.getElementById("st-accepted");
  const stBuffered = document.getElementById("st-buffered");
  const stMismatch = document.getElementById("st-mismatch");
  const stStale = document.getElementById("st-stale");
  const stBp = document.getElementById("st-bp");
  const stRouter = document.getElementById("st-router");

  let router;
  let session;
  let currentId;
  let segNum;
  let revNum;
  let lastLockedEvent;
  let releaseCount;
  let terminalCount;
  let draftMap;
  let ledgerRows;

  const PROVISIONAL_STEPS = [
    "Keep offline",
    "Keep offline voice",
    "Keep offline voice streams isolated.",
  ];

  function pushLedger(left, right, tone = "ok") {
    ledgerRows.unshift({ left, right, tone });
    if (ledgerRows.length > 18) ledgerRows.pop();
  }

  function registerFresh(id) {
    currentId = id;
    segNum = 1;
    revNum = 0;
    lastLockedEvent = null;
    releaseCount = 0;
    terminalCount = 0;
    draftMap = new Map();
    session = router.register(id, {
      maxBufferedEvents: 6,
      onReleaseDevice: (ev) => {
        releaseCount += 1;
        pushLedger(`onReleaseDevice #${releaseCount} (${ev.recordingId || id})`, `status=${ev.status}`, "warn");
      },
      onTerminal: (ev) => {
        terminalCount += 1;
        pushLedger(`onTerminal #${terminalCount} (${ev.recordingId || id})`, `${ev.status}${ev.reason ? `: ${ev.reason}` : ""}`, "guard");
      },
    });
    router.push(JSON.stringify({ type: "ready", recordingId: id }));
    pushLedger(`router.register("${id}", { maxBufferedEvents: 6 })`, "ready", "ok");
  }

  function resetLab() {
    router = createRecordingRouter({ maxRecordings: 16, maxBufferedEvents: 6 });
    ledgerRows = [];
    registerFresh("rec-A");
    renderLab();
  }

  function syncDraftFromEvents(events) {
    for (const ev of events) {
      draftMap.set(ev.segmentId, { text: ev.text, isFinal: ev.isFinal, rev: ev.revision });
    }
  }

  function renderLab() {
    const s = session.stats();
    const rs = router.stats();
    if (activeBadge) {
      activeBadge.textContent = `Active: ${currentId} (${s.status})`;
      activeBadge.className = "lab-badge " + (s.status === "ready" || s.status === "idle" ? "is-live" : "is-warn");
    }
    if (releaseBadge) {
      releaseBadge.textContent = `releaseStatus: ${s.releaseStatus}`;
      releaseBadge.className = "lab-badge " + (s.releaseStatus === "succeeded" ? "is-ok" : "");
    }
    if (stAccepted) stAccepted.textContent = String(s.acceptedEvents);
    if (stBuffered) stBuffered.textContent = `${s.bufferedEvents} / ${s.peakBufferedEvents}`;
    if (stMismatch) stMismatch.textContent = String(rs.rejections["recording-mismatch"]);
    if (stStale) stStale.textContent = String(rs.rejections["stale-or-duplicate"]);
    if (stBp) stBp.textContent = String(rs.rejections.backpressure);
    if (stRouter) stRouter.textContent = `${rs.activeRecordings} / ${rs.terminated}`;

    if (draftSurface) {
      draftSurface.replaceChildren();
      if (draftMap.size === 0) {
        const p = document.createElement("p");
        p.className = "draft-empty";
        p.textContent = s.bufferedEvents > 0
          ? `${s.bufferedEvents} event(s) queued in circular FIFO. Click "Drain FIFO (drainEvents)" to commit to draft.`
          : `No drained transcripts yet on ${currentId}. Stream a provisional revision or lock a final.`;
        draftSurface.appendChild(p);
      } else {
        for (const [segId, item] of draftMap.entries()) {
          const row = document.createElement("div");
          row.className = "draft-line";
          const tag = document.createElement("span");
          tag.className = `draft-tag ${item.isFinal ? "is-final" : "is-prov"}`;
          tag.textContent = `${segId}·r${item.rev} ${item.isFinal ? "FINAL" : "PROV"}`;
          const txt = document.createElement("span");
          txt.textContent = item.text;
          row.append(tag, txt);
          draftSurface.appendChild(row);
        }
      }
    }

    if (ledgerEl) {
      ledgerEl.replaceChildren();
      for (const item of ledgerRows) {
        const li = document.createElement("li");
        li.className = "ledger-row";
        li.dataset.tone = item.tone;
        const left = document.createElement("span");
        left.textContent = item.left;
        const right = document.createElement("span");
        right.className = "ledger-status";
        right.textContent = item.right;
        li.append(left, right);
        ledgerEl.appendChild(li);
      }
    }
  }

  document.getElementById("btn-rec-a-prov")?.addEventListener("click", () => {
    const segId = `seg-${segNum}`;
    const text = PROVISIONAL_STEPS[Math.min(revNum, PROVISIONAL_STEPS.length - 2)] + (revNum > 1 ? ` (rev ${revNum})` : "");
    const raw = JSON.stringify({ type: "transcript", recordingId: currentId, segmentId: segId, revision: revNum, text, isFinal: false });
    const parsed = parseVoiceStreamEvent(raw);
    const res = router.push(raw);
    if (res.status === "accepted") {
      syncDraftFromEvents(session.drainEvents());
      revNum += 1;
      pushLedger(`push(${currentId}, ${parsed?.segmentId}, r${parsed?.revision}, prov)`, "accepted", "ok");
    } else {
      pushLedger(`push(${currentId}, ${segId}, prov)`, `${res.status}: ${res.reason || "full"}`, "warn");
    }
    renderLab();
  });

  document.getElementById("btn-rec-a-final")?.addEventListener("click", () => {
    const segId = `seg-${segNum}`;
    const text = currentId === "rec-A"
      ? PROVISIONAL_STEPS[2]
      : `Recording ${currentId} locked cleanly without cross-talk.`;
    const payload = { type: "transcript", recordingId: currentId, segmentId: segId, revision: revNum, text, isFinal: true };
    const res = router.push(JSON.stringify(payload));
    if (res.status === "accepted") {
      lastLockedEvent = payload;
      syncDraftFromEvents(session.drainEvents());
      segNum += 1;
      revNum = 0;
      pushLedger(`push(${currentId}, ${segId}, r${payload.revision}, FINAL)`, "accepted + locked", "ok");
    } else {
      pushLedger(`push(${currentId}, ${segId}, FINAL)`, `${res.status}: ${res.reason || "full"}`, "warn");
    }
    renderLab();
  });

  document.getElementById("btn-switch-b")?.addEventListener("click", () => {
    const prevId = currentId;
    session.cancel("user-restarted");
    const nextId = prevId === "rec-A" ? "rec-B" : `rec-${Math.random().toString(36).slice(2, 5).toUpperCase()}`;
    registerFresh(nextId);
    renderLab();
    announce(`Cancelled ${prevId} and registered ${nextId}.`);
  });

  document.getElementById("btn-late-a")?.addEventListener("click", () => {
    if (currentId === "rec-A") {
      session.cancel("auto-switch-for-late-test");
      registerFresh("rec-B");
    }
    const raw = JSON.stringify({
      type: "transcript",
      recordingId: "rec-A",
      segmentId: "seg-1",
      revision: 99,
      text: "LATE FINAL FROM CANCELLED REC-A",
      isFinal: true,
    });
    const res = router.push(raw);
    pushLedger(`push(recordingId="rec-A", FINAL)`, `${res.status}: ${res.reason}`, "guard");
    renderLab();
    announce(`Late final from rec-A dropped (${res.reason}).`);
  });

  document.getElementById("btn-dup-final")?.addEventListener("click", () => {
    if (!lastLockedEvent) {
      const seed = { type: "transcript", recordingId: currentId, segmentId: `seg-${segNum}`, revision: revNum, text: "Locked final segment.", isFinal: true };
      const first = router.push(JSON.stringify(seed));
      if (first.status === "accepted") {
        lastLockedEvent = seed;
        syncDraftFromEvents(session.drainEvents());
        segNum += 1;
        revNum = 0;
      }
    }
    if (lastLockedEvent) {
      const dup = router.push(JSON.stringify({ ...lastLockedEvent, revision: lastLockedEvent.revision + 1 }));
      pushLedger(`push(${lastLockedEvent.segmentId}, dup FINAL)`, `${dup.status}: ${dup.reason}`, "warn");
    }
    renderLab();
  });

  document.getElementById("btn-burst")?.addEventListener("click", () => {
    let accepted = 0;
    let bp = 0;
    for (let i = 0; i < 8; i += 1) {
      const ev = {
        type: "transcript",
        recordingId: currentId,
        segmentId: `burst-${segNum}`,
        revision: revNum,
        text: `Burst chunk #${i + 1} queued in circular FIFO`,
        isFinal: false,
      };
      const res = router.push(ev);
      if (res.status === "accepted") {
        accepted += 1;
        revNum += 1;
      } else if (res.status === "backpressure") {
        bp += 1;
      }
    }
    pushLedger(`burst 8 events (cap 6)`, `${accepted} queued, ${bp} backpressure`, bp > 0 ? "warn" : "ok");
    renderLab();
  });

  document.getElementById("btn-drain")?.addEventListener("click", () => {
    const drained = session.drainEvents();
    syncDraftFromEvents(drained);
    pushLedger(`session.drainEvents()`, `drained ${drained.length} event(s)`, "ok");
    renderLab();
  });

  document.getElementById("btn-revoke")?.addEventListener("click", () => {
    const term = session.revoke("permission-revoked");
    pushLedger(`session.revoke()`, `${term.status} (queued text discarded)`, "guard");
    renderLab();
  });

  document.getElementById("btn-engine-err")?.addEventListener("click", () => {
    const res = router.push(JSON.stringify({ type: "error", recordingId: currentId, code: "aborted" }));
    pushLedger(`push({ type: "error", code: "aborted" })`, `${res.status} (buffered events remain drainable)`, "warn");
    renderLab();
  });

  document.getElementById("btn-lab-reset")?.addEventListener("click", () => {
    resetLab();
    announce("Session lab reset to rec-A.");
  });

  resetLab();
}

// ---------- 3. 16 kHz Mono PCM / WAV Validator & Waveform Canvas (mirrors local_voice.py) ----------
const wavState = {
  rate: 16000,
  channels: 1,
  bits: 16,
  duration: 2,
  truncated: false,
  oddData: false,
  oddCarryDemo: false,
};

function buildWavSpec() {
  const byteRate = wavState.rate * wavState.channels * (wavState.bits / 8);
  const blockAlign = wavState.channels * (wavState.bits / 8);
  let dataBytes = Math.round(wavState.duration * byteRate);
  if (wavState.oddData) dataBytes = Math.max(3, dataBytes | 1);
  const riffSize = wavState.truncated ? Math.max(4, dataBytes + 20) : 36 + dataBytes;
  const totalBytes = wavState.truncated ? 30 : 44 + dataBytes;

  // Exact local_voice.py _read_wav checks
  const errors = [];
  if (wavState.truncated || riffSize + 8 !== totalBytes) {
    errors.push({ field: "riff", msg: "InvalidAudioError: Invalid RIFF/WAVE header or size" });
  }
  if (wavState.channels !== 1 || wavState.rate !== 16000 || byteRate !== 32000 || blockAlign !== 2 || wavState.bits !== 16) {
    errors.push({ field: "fmt", msg: "InvalidAudioError: Expected mono 16 kHz signed 16-bit PCM WAV" });
  }
  if (dataBytes <= 0 || dataBytes > 9_600_000 || dataBytes % 2 !== 0) {
    errors.push({ field: "data", msg: "InvalidAudioError: Expected complete PCM samples up to five minutes" });
  }
  return { byteRate, blockAlign, dataBytes, riffSize, totalBytes, errors };
}

function drawWavCanvas() {
  const canvas = document.getElementById("wav-canvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;

  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const rect = canvas.getBoundingClientRect();
  const w = Math.max(240, Math.round(rect.width || 520));
  const h = 132;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  const spec = buildWavSpec();
  const ok = spec.errors.length === 0;
  const lineCol = readToken("--line-strong");
  const waveCol = ok ? readToken("--accent") : readToken("--warn");

  // Center baseline
  ctx.strokeStyle = lineCol;
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(0, h / 2);
  ctx.lineTo(w, h / 2);
  ctx.stroke();

  // Synthesized 16 kHz speech-like formant envelope
  ctx.strokeStyle = waveCol;
  ctx.lineWidth = 1.75;
  ctx.beginPath();
  const freqScale = wavState.rate / 16000;
  const samples = Math.min(w, 360);
  for (let i = 0; i < samples; i += 1) {
    const t = i / samples;
    const env = Math.sin(t * Math.PI) * (0.45 + 0.55 * Math.abs(Math.sin(t * 14.0)));
    const carrier = Math.sin(t * 92 * freqScale) * 0.65 + Math.sin(t * 210 * freqScale) * 0.35;
    const amp = wavState.duration <= 0 ? 0 : env * carrier * (h * 0.39);
    const x = (i / (samples - 1)) * w;
    const y = h / 2 - amp;
    if (i === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  }
  ctx.stroke();
}

function renderWavValidator() {
  const spec = buildWavSpec();
  const ok = spec.errors.length === 0;
  const badge = document.getElementById("wav-badge");
  const sizeBadge = document.getElementById("wav-size-badge");
  const verdict = document.getElementById("wav-verdict");
  const hexGrid = document.getElementById("wav-hex-grid");
  const carryNote = document.getElementById("wav-carry-note");

  if (badge) {
    badge.textContent = ok ? "VALID PCM WAV" : "INVALID AUDIO";
    badge.className = `lab-badge ${ok ? "is-ok" : "is-danger"}`;
  }
  if (sizeBadge) {
    sizeBadge.textContent = `${spec.totalBytes.toLocaleString()} bytes`;
  }
  if (verdict) {
    verdict.className = `verdict-box ${ok ? "is-pass" : "is-fail"}`;
    verdict.textContent = ok
      ? `PASS — Mono 16 kHz signed 16-bit LE PCM WAV (${spec.dataBytes.toLocaleString()} PCM bytes, ${wavState.duration}s <= 300s cap).`
      : spec.errors.map((e) => e.msg).join(" | ");
  }

  if (hexGrid) {
    const fields = [
      { name: "00..03 ChunkID", val: "RIFF", err: false },
      { name: "04..07 ChunkSize", val: String(spec.riffSize), err: wavState.truncated },
      { name: "08..11 Format", val: "WAVE", err: false },
      { name: "20..21 AudioFmt", val: "1 (PCM)", err: false },
      { name: "22..23 Channels", val: String(wavState.channels), err: wavState.channels !== 1 },
      { name: "24..27 SampleRate", val: `${wavState.rate} Hz`, err: wavState.rate !== 16000 },
      { name: "28..31 ByteRate", val: `${spec.byteRate} B/s`, err: spec.byteRate !== 32000 },
      { name: "32..33 BlockAlign", val: `${spec.blockAlign} B`, err: spec.blockAlign !== 2 },
      { name: "34..35 Bits/Sample", val: `${wavState.bits}-bit`, err: wavState.bits !== 16 },
      { name: "40..43 DataSize", val: `${spec.dataBytes} B`, err: spec.dataBytes <= 0 || spec.dataBytes > 9_600_000 || spec.dataBytes % 2 !== 0 },
    ];
    hexGrid.replaceChildren();
    for (const f of fields) {
      const div = document.createElement("div");
      div.className = `hex-field${f.err ? " is-err" : ""}`;
      const n = document.createElement("span");
      n.className = "hex-name";
      n.textContent = f.name;
      const v = document.createElement("span");
      v.className = "hex-val";
      v.textContent = f.val;
      div.append(n, v);
      hexGrid.appendChild(div);
    }
  }

  if (carryNote) {
    carryNote.textContent = wavState.oddCarryDemo
      ? "decode() chunk [319 B] emits 318 B + carries 1 trailing byte -> chunk [321 B] prepends carried byte -> emits 322 B (640 B exact, 0 dropped samples)."
      : "Even 16-bit PCM chunks pass directly to process_raw / process_view. Click \"Split odd-byte carry\" to verify odd-chunk recombination.";
  }

  drawWavCanvas();
}

const wavRateEl = document.getElementById("wav-rate");
const wavChEl = document.getElementById("wav-ch");
const wavBitsEl = document.getElementById("wav-bits");
const wavDurEl = document.getElementById("wav-dur");

function syncWavInputs() {
  if (wavRateEl) wavRateEl.value = String(wavState.rate);
  if (wavChEl) wavChEl.value = String(wavState.channels);
  if (wavBitsEl) wavBitsEl.value = String(wavState.bits);
  if (wavDurEl) wavDurEl.value = String(wavState.duration);
}

wavRateEl?.addEventListener("change", () => { wavState.rate = Number(wavRateEl.value); wavState.truncated = false; wavState.oddData = false; renderWavValidator(); });
wavChEl?.addEventListener("change", () => { wavState.channels = Number(wavChEl.value); wavState.truncated = false; wavState.oddData = false; renderWavValidator(); });
wavBitsEl?.addEventListener("change", () => { wavState.bits = Number(wavBitsEl.value); wavState.truncated = false; wavState.oddData = false; renderWavValidator(); });
wavDurEl?.addEventListener("input", () => { wavState.duration = Math.max(0, Number(wavDurEl.value) || 0); wavState.truncated = false; wavState.oddData = false; renderWavValidator(); });

for (const btn of document.querySelectorAll("[data-wav-preset]")) {
  btn.addEventListener("click", () => {
    const p = btn.getAttribute("data-wav-preset");
    Object.assign(wavState, { rate: 16000, channels: 1, bits: 16, duration: 2, truncated: false, oddData: false, oddCarryDemo: false });
    if (p === "odd-carry") wavState.oddCarryDemo = true;
    if (p === "rate441") wavState.rate = 44100;
    if (p === "stereo") wavState.channels = 2;
    if (p === "truncated") wavState.truncated = true;
    if (p === "odd-data") wavState.oddData = true;
    syncWavInputs();
    renderWavValidator();
  });
}
renderWavValidator();

// ---------- 4. Exact English WER & Chinese CER Diff Calculator (mirrors bench_wer_cer.py) ----------
let werMode = "en";

function normalizeEnglishWords(text) {
  const norm = String(text || "").normalize("NFC").toLowerCase().replace(/\u2019|\u2018/g, "'");
  return norm.match(/[a-z0-9]+(?:'[a-z0-9]+)*/g) || [];
}

function normalizeChineseChars(text) {
  const norm = String(text || "").normalize("NFC").toLowerCase();
  const out = [];
  for (const ch of norm) {
    if (/\s/.test(ch)) continue;
    if (/[\p{P}\p{Z}\p{C}]/u.test(ch)) continue;
    out.push(ch);
  }
  return out;
}

// Mirrors bench_wer_cer.py exact lexicographic (edits, substitutions) cost + backtrace for token diff.
function alignWithOps(ref, hyp) {
  const m = ref.length;
  const n = hyp.length;
  const unit = Math.max(m, n) + 1;
  const dp = Array.from({ length: m + 1 }, () => new Int32Array(n + 1));
  const op = Array.from({ length: m + 1 }, () => new Uint8Array(n + 1)); // 0=eq, 1=sub, 2=del, 3=ins

  for (let i = 1; i <= m; i += 1) { dp[i][0] = i * unit; op[i][0] = 2; }
  for (let j = 1; j <= n; j += 1) { dp[0][j] = j * unit; op[0][j] = 3; }

  for (let i = 1; i <= m; i += 1) {
    for (let j = 1; j <= n; j += 1) {
      if (ref[i - 1] === hyp[j - 1]) {
        dp[i][j] = dp[i - 1][j - 1];
        op[i][j] = 0;
      } else {
        const subCost = unit + dp[i - 1][j - 1] + 1;
        const delCost = unit + dp[i - 1][j];
        const insCost = unit + dp[i][j - 1];
        if (delCost <= subCost && delCost <= insCost) {
          dp[i][j] = delCost; op[i][j] = 2;
        } else if (insCost <= subCost) {
          dp[i][j] = insCost; op[i][j] = 3;
        } else {
          dp[i][j] = subCost; op[i][j] = 1;
        }
      }
    }
  }

  let s = 0, d = 0, ins = 0;
  const steps = [];
  let i = m, j = n;
  while (i > 0 || j > 0) {
    const code = op[i][j];
    if (code === 0) {
      steps.push({ kind: "eq", ref: ref[i - 1], hyp: hyp[j - 1] });
      i -= 1; j -= 1;
    } else if (code === 1) {
      s += 1;
      steps.push({ kind: "sub", ref: ref[i - 1], hyp: hyp[j - 1] });
      i -= 1; j -= 1;
    } else if (code === 2) {
      d += 1;
      steps.push({ kind: "del", ref: ref[i - 1], hyp: "" });
      i -= 1;
    } else {
      ins += 1;
      steps.push({ kind: "ins", ref: "", hyp: hyp[j - 1] });
      j -= 1;
    }
  }
  steps.reverse();
  const rate = m === 0 ? (n === 0 ? 0 : 1) : (s + d + ins) / m;
  return { rate, s, d, ins, nRef: m, nHyp: n, steps };
}

const werRefEl = document.getElementById("wer-ref");
const werHypEl = document.getElementById("wer-hyp");
const werRateEl = document.getElementById("wer-rate");
const werFormulaEl = document.getElementById("wer-formula");
const werSEl = document.getElementById("wer-s");
const werDEl = document.getElementById("wer-d");
const werIEl = document.getElementById("wer-i");
const werDiffEl = document.getElementById("wer-diff");
const werUnitBadge = document.getElementById("wer-unit-badge");
const werModeEnBtn = document.getElementById("wer-mode-en");
const werModeZhBtn = document.getElementById("wer-mode-zh");

function setWerMode(mode) {
  werMode = mode;
  if (werModeEnBtn) {
    werModeEnBtn.setAttribute("aria-pressed", mode === "en" ? "true" : "false");
    werModeEnBtn.className = `btn btn-xs ${mode === "en" ? "btn-primary" : "btn-secondary"}`;
  }
  if (werModeZhBtn) {
    werModeZhBtn.setAttribute("aria-pressed", mode === "zh" ? "true" : "false");
    werModeZhBtn.className = `btn btn-xs ${mode === "zh" ? "btn-primary" : "btn-secondary"}`;
  }
  if (werUnitBadge) werUnitBadge.textContent = mode === "en" ? "English word tokens" : "CJK/Latin char tokens";
  renderWer();
}

function renderWer() {
  const refText = werRefEl?.value || "";
  const hypText = werHypEl?.value || "";
  const refTokens = werMode === "en" ? normalizeEnglishWords(refText) : normalizeChineseChars(refText);
  const hypTokens = werMode === "en" ? normalizeEnglishWords(hypText) : normalizeChineseChars(hypText);
  const res = alignWithOps(refTokens, hypTokens);

  if (werRateEl) werRateEl.textContent = `${(res.rate * 100).toFixed(2)}%`;
  if (werFormulaEl) werFormulaEl.textContent = `(${res.s} S + ${res.d} D + ${res.ins} I) / ${res.nRef} N`;
  if (werSEl) werSEl.textContent = String(res.s);
  if (werDEl) werDEl.textContent = String(res.d);
  if (werIEl) werIEl.textContent = String(res.ins);

  if (werDiffEl) {
    werDiffEl.replaceChildren();
    if (res.steps.length === 0) {
      const span = document.createElement("span");
      span.className = "draft-empty";
      span.textContent = "Enter reference and hypothesis text to inspect S/D/I edit alignment.";
      werDiffEl.appendChild(span);
    } else {
      for (const st of res.steps) {
        const chip = document.createElement("span");
        chip.className = `diff-tok is-${st.kind}`;
        const opLabel = document.createElement("span");
        opLabel.className = "diff-op";
        const body = document.createElement("span");
        if (st.kind === "eq") {
          opLabel.textContent = "OK";
          body.textContent = st.ref;
        } else if (st.kind === "sub") {
          opLabel.textContent = "SUB";
          body.textContent = `${st.ref} -> ${st.hyp}`;
        } else if (st.kind === "del") {
          opLabel.textContent = "DEL";
          body.textContent = st.ref;
        } else {
          opLabel.textContent = "INS";
          body.textContent = st.hyp;
        }
        chip.append(opLabel, body);
        werDiffEl.appendChild(chip);
      }
    }
  }
}

werModeEnBtn?.addEventListener("click", () => setWerMode("en"));
werModeZhBtn?.addEventListener("click", () => setWerMode("zh"));
werRefEl?.addEventListener("input", renderWer);
werHypEl?.addEventListener("input", renderWer);

const WER_PRESETS = {
  "en-selfcheck": { mode: "en", ref: "Cancel dictation and start again", hyp: "cancel dictation start again" },
  "en-dictation": { mode: "en", ref: "Go forward ten meters and stop at the gate.", hyp: "go forward ten meter and stop at gate" },
  "zh-selfcheck": { mode: "zh", ref: "今天天气很好", hyp: "今天天晴很好" },
  "zh-mixed": { mode: "zh", ref: "离线语音 16kHz 采样率测试通过。", hyp: "离线声音 16kHz 采样率测试已经通过" },
};

for (const btn of document.querySelectorAll("[data-wer-preset]")) {
  btn.addEventListener("click", () => {
    const p = WER_PRESETS[btn.getAttribute("data-wer-preset") || ""];
    if (!p) return;
    if (werRefEl) werRefEl.value = p.ref;
    if (werHypEl) werHypEl.value = p.hyp;
    setWerMode(p.mode);
  });
}
renderWer();

// ---------- 5. Footer Monumental Specimen + Floating 264px Inspector ----------
const ftState = {
  cadence: 750,
  scenario: "normal", // normal | late | revoke
  lang: "en",         // en | zh
  paused: false,
  step: 0,
  timer: 0,
  phase: 0.6,
};

const SPECIMEN_COPY = {
  en: {
    normal: [
      { tag: "rec-B · prov r0", lock: "seg-1 · provisional", lockState: "locked", text: "Go forward...", termL: "onReleaseDevice(0) -> active", termR: "buffered 0" },
      { tag: "rec-B · prov r1", lock: "seg-1 · provisional", lockState: "locked", text: "Go forward ten...", termL: "onReleaseDevice(0) -> active", termR: "buffered 0" },
      { tag: "rec-B · locked", lock: "seg-1 · final locked", lockState: "locked", text: "Go forward ten meters.", termL: "onReleaseDevice(1) -> onTerminal(1)", termR: "0 leaks" },
    ],
    late: [
      { tag: "rec-A · cancelled", lock: "rec-A · terminated", lockState: "revoked", text: "Switching to fresh recording rec-B...", termL: "onReleaseDevice(1) -> cancelled", termR: "rec-A closed" },
      { tag: "rec-B · active", lock: "seg-1 · provisional", lockState: "locked", text: "Start clean second draft.", termL: "router.active = 1 (rec-B)", termR: "0 cross-talk" },
      { tag: "rec-B · guarded", lock: "rec-A final dropped", lockState: "guard", text: "Start clean second draft. (Late rec-A final ignored: recording-mismatch)", termL: "rejections.mismatch = 1", termR: "0 leaks" },
    ],
    revoke: [
      { tag: "rec-C · active", lock: "seg-1 · streaming", lockState: "locked", text: "Buffering local PCM frames...", termL: "onReleaseDevice(0) -> pending", termR: "buffered 2" },
      { tag: "rec-C · revoked", lock: "permission revoked", lockState: "revoked", text: "Microphone revoked — unconsumed queue cleared immediately.", termL: "onReleaseDevice(1) -> onTerminal(1)", termR: "queue 0" },
    ],
  },
  zh: {
    normal: [
      { tag: "rec-B · prov r0", lock: "seg-1 · 暂定草稿", lockState: "locked", text: "向前走...", termL: "onReleaseDevice(0) -> active", termR: "buffered 0" },
      { tag: "rec-B · prov r1", lock: "seg-1 · 暂定草稿", lockState: "locked", text: "向前走十...", termL: "onReleaseDevice(0) -> active", termR: "buffered 0" },
      { tag: "rec-B · locked", lock: "seg-1 · 终稿已锁定", lockState: "locked", text: "向前走十米，离线转写已锁定。", termL: "onReleaseDevice(1) -> onTerminal(1)", termR: "0 串台" },
    ],
    late: [
      { tag: "rec-A · cancelled", lock: "rec-A · 已取消", lockState: "revoked", text: "已取消旧录音 rec-A，切换至 rec-B...", termL: "onReleaseDevice(1) -> cancelled", termR: "rec-A 关闭" },
      { tag: "rec-B · active", lock: "seg-1 · 隔离会话", lockState: "locked", text: "新的中文草稿保持干净。", termL: "router.active = 1 (rec-B)", termR: "0 串台" },
      { tag: "rec-B · guarded", lock: "已丢弃 rec-A 延迟终稿", lockState: "guard", text: "新的中文草稿保持干净。（旧录音延迟终稿已丢弃：recording-mismatch）", termL: "rejections.mismatch = 1", termR: "0 污染" },
    ],
    revoke: [
      { tag: "rec-C · active", lock: "seg-1 · 流式缓冲", lockState: "locked", text: "正在本地缓冲 16 kHz PCM 音频帧...", termL: "onReleaseDevice(0) -> pending", termR: "buffered 2" },
      { tag: "rec-C · revoked", lock: "麦克风权限已撤销", lockState: "revoked", text: "权限撤销 — 队列未消费文本已立即清空，设备释放仅触发一次。", termL: "onReleaseDevice(1) -> onTerminal(1)", termR: "queue 0" },
    ],
  },
};

function drawFooterWave() {
  const canvas = document.getElementById("fm-wave");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;

  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const rect = canvas.getBoundingClientRect();
  const w = Math.max(240, Math.round(rect.width || 380));
  const h = 108;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  const lineCol = readToken("--line-strong");
  const accent = readToken("--accent");
  const muted = readToken("--text-3");

  ctx.strokeStyle = lineCol;
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(0, h / 2);
  ctx.lineTo(w, h / 2);
  ctx.stroke();

  const bars = 38;
  const gap = 4;
  const bw = Math.max(2, (w - (bars + 1) * gap) / bars);
  const quiet = ftState.scenario === "revoke" && ftState.step > 0;
  const guard = ftState.scenario === "late" && ftState.step === 2;

  for (let i = 0; i < bars; i += 1) {
    const t = i / bars;
    const amp = quiet
      ? 0.08
      : (0.18 + 0.72 * Math.abs(Math.sin(t * 7.4 + ftState.phase) * Math.cos(t * 3.1 - ftState.phase * 0.6)));
    const bh = Math.max(4, amp * (h * 0.78));
    const x = gap + i * (bw + gap);
    const y = (h - bh) / 2;
    ctx.fillStyle = quiet ? muted : (guard && i % 5 === 0 ? readToken("--warn") : accent);
    ctx.globalAlpha = quiet ? 0.45 : 0.85;
    ctx.fillRect(x, y, bw, bh);
  }
  ctx.globalAlpha = 1;
}

function renderFooterSpecimen() {
  const frames = SPECIMEN_COPY[ftState.lang][ftState.scenario];
  const frame = frames[ftState.step % frames.length];
  const selTag = document.getElementById("fm-sel-tag");
  const lockEl = document.getElementById("fm-lock");
  const txEl = document.getElementById("fm-transcript");
  const termL = document.getElementById("fm-term-left");
  const termR = document.getElementById("fm-term-right");

  if (selTag) selTag.textContent = frame.tag;
  if (lockEl) {
    lockEl.textContent = frame.lock;
    lockEl.dataset.state = frame.lockState;
  }
  if (txEl) txEl.textContent = frame.text;
  if (termL) termL.textContent = frame.termL;
  if (termR) termR.textContent = frame.termR;
  drawFooterWave();
}

function initFooterSpecimen() {
  const cadenceInput = document.getElementById("ft-cadence");
  const cadenceTrack = document.getElementById("ft-cadence-track");
  const outCadence = document.getElementById("out-cadence");
  const outAccent = document.getElementById("out-accent");
  const outScenario = document.getElementById("out-scenario");
  const outLang = document.getElementById("out-lang");
  const playToggle = document.getElementById("ft-play-toggle");
  const playIcon = document.getElementById("ft-play-icon");
  const playLabel = document.getElementById("ft-play-label");

  const ACCENT_LABELS = { rose: "Studio Rose", amber: "VU Amber", emerald: "Floor Green", cobalt: "Tape Blue" };
  const SCENARIO_LABELS = { normal: "Normal", late: "Late Rec-A", revoke: "Revoke Mic" };
  const SCENARIO_MODES = { normal: 0, late: 1, revoke: 2 };

  function syncCadence() {
    if (!cadenceInput || !cadenceTrack) return;
    const min = Number(cadenceInput.min);
    const max = Number(cadenceInput.max);
    const val = Number(cadenceInput.value);
    ftState.cadence = val;
    const p = (val - min) / (max - min);
    cadenceTrack.style.setProperty("--p", p.toFixed(4));
    if (outCadence) outCadence.textContent = `${val} ms`;
  }

  function scheduleSpecimen() {
    clearTimeout(ftState.timer);
    if (reducedMq.matches || ftState.paused || document.hidden) return;
    ftState.timer = setTimeout(() => {
      // Run real createVoiceSession check on each tick to keep runtime live
      if (runtime) {
        const s = runtime.createVoiceSession({ recordingId: "rec-B" });
        s.push({ type: "transcript", recordingId: "rec-B", segmentId: "s1", revision: 0, text: "tick", isFinal: true });
        if (ftState.scenario === "revoke") s.revoke("permission-revoked");
      }
      ftState.step += 1;
      ftState.phase += 0.55;
      renderFooterSpecimen();
      scheduleSpecimen();
    }, ftState.cadence);
  }

  if (reducedMq.matches) {
    ftState.paused = true;
    ftState.step = 2;
  }

  function syncPlayButton() {
    if (!playToggle) return;
    playToggle.setAttribute("aria-pressed", ftState.paused ? "true" : "false");
    if (playIcon) playIcon.setAttribute("href", ftState.paused ? "#icon-play" : "#icon-pause");
    if (playLabel) playLabel.textContent = ftState.paused ? "Play stream" : "Pause stream";
  }

  cadenceInput?.addEventListener("input", () => {
    syncCadence();
    scheduleSpecimen();
  });
  cadenceInput?.addEventListener("pointerdown", () => cadenceTrack?.setAttribute("data-dragging", ""));
  window.addEventListener("pointerup", () => cadenceTrack?.removeAttribute("data-dragging"), { passive: true });

  for (const r of document.querySelectorAll('input[name="ft-accent"]')) {
    r.addEventListener("change", () => {
      if (!r.checked) return;
      const val = r.value;
      if (val === "rose") document.documentElement.removeAttribute("data-accent");
      else document.documentElement.setAttribute("data-accent", val);
      if (outAccent) outAccent.textContent = ACCENT_LABELS[val] || val;
      syncShaderPalettes();
      drawWavCanvas();
      drawFooterWave();
    });
  }

  for (const r of document.querySelectorAll('input[name="ft-scenario"]')) {
    r.addEventListener("change", () => {
      if (!r.checked) return;
      ftState.scenario = r.value;
      ftState.step = ftState.scenario === "normal" ? 2 : (ftState.scenario === "late" ? 2 : 1);
      if (outScenario) outScenario.textContent = SCENARIO_LABELS[ftState.scenario] || ftState.scenario;
      footerShader.setParams({ mode: SCENARIO_MODES[ftState.scenario] ?? 0 });
      renderFooterSpecimen();
      scheduleSpecimen();
    });
  }

  for (const r of document.querySelectorAll('input[name="ft-lang"]')) {
    r.addEventListener("change", () => {
      if (!r.checked) return;
      ftState.lang = r.value;
      if (outLang) outLang.textContent = ftState.lang === "zh" ? "中文" : "English";
      renderFooterSpecimen();
    });
  }

  playToggle?.addEventListener("click", () => {
    ftState.paused = !ftState.paused;
    syncPlayButton();
    if (!ftState.paused) {
      ftState.step += 1;
      ftState.phase += 0.55;
      renderFooterSpecimen();
      scheduleSpecimen();
    } else {
      clearTimeout(ftState.timer);
    }
    announce(ftState.paused ? "Footer specimen stream paused." : "Footer specimen stream playing.");
  });

  document.addEventListener("visibilitychange", scheduleSpecimen);
  syncCadence();
  syncPlayButton();
  ftState.step = 2;
  renderFooterSpecimen();
  scheduleSpecimen();
}

// ---------- 3-Layer Gentle Footer Scroll Parallax (0px at bottom & reduced motion) ----------
const footerMonitorWrap = document.getElementById("footer-monitor-wrap");
const footerTweak = document.getElementById("footer-tweak");
const footerBand = document.getElementById("footer-band");

function updateParallax() {
  if (!footerEl || !footerMonitorWrap || !footerTweak || !footerBand) return;
  if (reducedMq.matches || stackedFooterMq.matches) {
    footerMonitorWrap.style.transform = "";
    footerTweak.style.transform = "";
    footerBand.style.transform = "";
    return;
  }
  const rect = footerEl.getBoundingClientRect();
  const vh = window.innerHeight || 900;
  const maxScroll = Math.max(1, document.documentElement.scrollHeight - vh);
  const atBottom = window.scrollY >= maxScroll - 2;
  const progress = atBottom ? 1 : Math.max(0, Math.min(1, (vh - rect.top) / Math.max(1, rect.height)));
  const remain = 1 - progress;
  footerMonitorWrap.style.transform = `translate3d(0, ${(remain * 28).toFixed(1)}px, 0)`;
  footerTweak.style.transform = `translate3d(0, ${(remain * 18).toFixed(1)}px, 0)`;
  footerBand.style.transform = `translate3d(0, ${(remain * 10).toFixed(1)}px, 0)`;
}

let scrollRaf = 0;
function onScroll() {
  if (scrollRaf) return;
  scrollRaf = requestAnimationFrame(() => {
    scrollRaf = 0;
    updateNav();
    updateParallax();
  });
}

window.addEventListener("scroll", onScroll, { passive: true });
window.addEventListener("resize", () => { updateNav(); updateParallax(); }, { passive: true });
reducedMq.addEventListener("change", () => { updateParallax(); });
updateNav();
updateParallax();

// Start loading the real compiled ./dist/index.js module
loadRuntime();

const loadTrack = () => {
  const mod = "./" + "track.js";
  import(mod).then((m) => m.initTracking?.()).catch(() => {});
};
if (document.readyState === "complete") loadTrack();
else window.addEventListener("load", loadTrack, { once: true });
