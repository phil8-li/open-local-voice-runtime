import { initFamily, announce } from "./family-motion.js";

initFamily();
for (const button of document.querySelectorAll(".beat-nav button:disabled")) button.disabled = false;
const footerRun = document.getElementById("footer-run");
if (footerRun) footerRun.disabled = false;

const track = () => import("./track.js").then((m) => m.initTracking()).catch(() => {});
if (document.readyState === "complete") track();
else addEventListener("load", track, { once: true });

const byId = (id) => document.getElementById(id);
const sentence = "Go forward ten meters.";
const sample = (recordingId, text, isFinal = true) => ({
  type: "transcript", recordingId, segmentId: "1", revision: isFinal ? 1 : 0, text, isFinal,
});
const oldFinal = sample("A", "Go backward ten meters.");
const newFinal = sample("B", sentence);

// Each run starts with fresh registrations. No text from a different run is reused.
function session(createRecordingRouter, initial) {
  const router = createRecordingRouter();
  const a = router.register("A");
  router.push(sample("A", "Go backward", false));
  a.cancel();
  const b = router.register("B");
  let draft;
  function send(event) {
    const result = router.push(event);
    for (const update of b.drainEvents()) draft = update.text;
    return { result, draft };
  }
  return { send, draft: send(initial).draft };
}

function setupHero(createRecordingRouter) {
  const take = session(createRecordingRouter, newFinal);
  const stage = byId("hero-stage");
  const draftEl = byId("draft");
  const statusEl = byId("hero-status");
  const run = byId("hero-run");
  const pulse = stage?.querySelector(".cut-pulse");
  const blade = stage?.querySelector(".cut-blade");

  draftEl.textContent = take.draft;
  run.disabled = false;
  run.addEventListener("click", () => {
    const { result, draft } = take.send(oldFinal);
    draftEl.textContent = draft;
    const held = result.status === "ignored" && draft === take.draft;
    statusEl.replaceChildren();
    if (held) {
      const code = document.createElement("strong");
      code.className = "status-reason";
      code.textContent = result.reason;
      const note = document.createElement("span");
      note.textContent = "Ignored. Draft B unchanged.";
      statusEl.append(code, " ", note);
    } else {
      statusEl.textContent = result.status;
    }
    stage.dataset.tested = held ? "true" : "false";

    if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    if (pulse) {
      for (const a of pulse.getAnimations()) a.cancel();
      pulse.animate(
        [
          { transform: "translateX(-100%)", opacity: 0 },
          { transform: "translateX(-10%)", opacity: 0.9, offset: 0.55 },
          { transform: "translateX(0%)", opacity: 0.95, offset: 0.72 },
          { transform: "translateX(0%)", opacity: 0 },
        ],
        { duration: 360, easing: "cubic-bezier(0.16, 1, 0.3, 1)" },
      );
    }
    if (blade) {
      for (const a of blade.getAnimations()) a.cancel();
      blade.animate(
        [{ opacity: 1, filter: "brightness(1)" }, { opacity: 1, filter: "brightness(1.9)", offset: 0.4 }, { opacity: 1, filter: "brightness(1)" }],
        { delay: 140, duration: 280, easing: "cubic-bezier(0.16, 1, 0.3, 1)" },
      );
    }
  });
}

// Word edit distance for the lowercase English substitution pair in test_bench_wer_cer.py.
function errorRate(expected, actual) {
  const words = expected.split(" ");
  let row = Array.from({ length: words.length + 1 }, (_, i) => i);
  for (const word of actual.split(" ")) {
    const next = [row[0] + 1];
    words.forEach((ref, i) => next.push(Math.min(row[i + 1] + 1, next[i] + 1, row[i] + Number(word !== ref))));
    row = next;
  }
  const errors = row.at(-1);
  return `${100 * errors / words.length}% word error rate (${errors} of ${words.length} words)`;
}

function setupDemo(createRecordingRouter) {
  const tabs = document.querySelector("#demo [data-tabs]");
  const cases = {
    late: [newFinal, oldFinal, "Late final from A"],
    repeat: [newFinal, newFinal, "Repeated final from B"],
    correct: [sample("B", "Go forward two meters.", false), newFinal, "Corrected final from B"],
    rate: [sample("B", "go", false), sample("B", "go backward ten meters"), "Final from B"],
  };
  function show(value) {
    const [initial, event, label] = cases[value];
    const { result, draft } = session(createRecordingRouter, initial).send(event);
    const expected = "go forward ten meters";
    const answerEl = byId("sample-answer");
    byId("sample-event").textContent = `${label}: ${event.text}`;
    byId("sample-before").textContent = value === "rate" ? `Expected: ${expected}` : `Before: ${initial.text}`;
    byId("sample-draft").textContent = draft;
    answerEl.textContent = result.reason ? `${result.status} · ${result.reason}` : result.status;
    answerEl.dataset.status = result.status;
    byId("demo-status").textContent = value === "rate" ? errorRate(expected, draft)
      : draft === initial.text ? "Draft B unchanged" : "Draft B updated";
    byId("demo-copy").dataset.copy = JSON.stringify(event, null, 2);
    if (tabs.contains(document.activeElement)) {
      announce(`${label}. ${answerEl.textContent}. Draft B: ${draft}`);
    }
  }
  show("late");
  tabs.addEventListener("tabs:change", (e) => show(e.detail.value));
  for (const button of tabs.querySelectorAll("button")) button.disabled = false;
  byId("demo-copy").disabled = false;
}

try {
  const { createRecordingRouter } = await import("./dist/index.js");
  setupDemo(createRecordingRouter);
  setupHero(createRecordingRouter);
} catch {
  byId("hero-status").textContent = "Demo did not load. Showing the static sample.";
  byId("demo-status").textContent = "Demo did not load. Showing the static sample.";
}
