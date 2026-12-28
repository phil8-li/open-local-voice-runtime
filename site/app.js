import { initFamily, announce } from "./family-motion.js";

initFamily();
const track = () => import("./track.js").then(m => m.initTracking()).catch(() => {});
if (document.readyState === "complete") track();
else addEventListener("load", track, { once: true });

const byId = id => document.getElementById(id);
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
  byId("draft").textContent = take.draft;
  const run = byId("hero-run");
  run.disabled = false;
  run.addEventListener("click", () => {
    const { result, draft } = take.send(oldFinal);
    byId("draft").textContent = draft;
    byId("hero-status").textContent = result.status === "ignored" && draft === take.draft
      ? `Ignored. Draft B unchanged (${result.reason})` : result.status;
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    document.querySelectorAll(".ring .cancelled i").forEach((bar, i) => {
      for (const animation of bar.getAnimations()) animation.cancel();
      bar.animate([{ filter: "brightness(1)" }, { filter: "brightness(3.5)" }, { filter: "brightness(1)" }],
        { delay: i * 13, duration: 210 });
    });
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
  const index = document.querySelector("[data-index]");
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
    byId("sample-event").textContent = `${label}: ${event.text}`;
    byId("sample-before").textContent = value === "rate" ? `Expected: ${expected}` : `Before: ${initial.text}`;
    byId("sample-draft").textContent = draft;
    byId("sample-answer").textContent = result.reason ? `${result.status} · ${result.reason}` : result.status;
    byId("demo-status").textContent = value === "rate" ? errorRate(expected, draft)
      : draft === initial.text ? "Draft B unchanged" : "Draft B updated";
    byId("demo-copy").dataset.copy = JSON.stringify(event, null, 2);
    if (index.contains(document.activeElement)) announce(`${label}. ${byId("sample-answer").textContent}. Draft B: ${draft}`);
  }
  show("late");
  index.addEventListener("index:change", e => show(e.detail.value));
  for (const button of index.querySelectorAll("button")) button.disabled = false;
  byId("demo-copy").disabled = false;
}

try {
  const { createRecordingRouter } = await import("./dist/index.js");
  setupDemo(createRecordingRouter);
  setupHero(createRecordingRouter);
} catch {
  for (const id of ["hero-status", "demo-status"]) byId(id).textContent = "Demo did not load. Showing the sample result.";
}
