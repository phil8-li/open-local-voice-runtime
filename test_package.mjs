// The packed archive in an empty folder, as a consumer gets it. No network.
import assert from "node:assert/strict"
import { execFileSync } from "node:child_process"
import { copyFileSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { after, test } from "node:test"
import { gzipSync } from "node:zlib"

const root = import.meta.dirname
const folder = mkdtempSync(join(tmpdir(), "voice-consumer-"))
after(() => rmSync(folder, { recursive: true }))
const run = (command, args, cwd = folder) => execFileSync(command, args, { cwd, encoding: "utf8" })
const npm = process.platform === "win32" ? "npm.cmd" : "npm"
const [packed] = JSON.parse(run(npm, ["pack", "--json", "--ignore-scripts", "--pack-destination", folder], root))
writeFileSync(join(folder, "package.json"), JSON.stringify({ private: true, type: "module" }))
run(npm, ["install", "--offline", "--no-audit", "--no-fund", `./${packed.filename}`])

test("the archive holds the build, its types and the license, and nothing else", () => {
  assert.deepEqual(packed.files.map(({ path }) => path).sort(), ["LICENSE", "README.md", "dist/display.d.ts", "dist/display.js", "dist/index.d.ts", "dist/index.js",
    "dist/pcm.d.ts", "dist/pcm.js", "package.json"])
  assert.deepEqual(readdirSync(join(folder, "node_modules")).filter((name) => !name.startsWith(".")), ["@phil8-li"])
})

test("captured audio and a session work from the installed package", () => {
  const output = run(process.execPath, ["--input-type=module", "-e", `
    import { createLongAudioSession, joinTranscript } from "@phil8-li/open-local-voice-runtime"
    import { createPcmNormalizer, encodePcm16 } from "@phil8-li/open-local-voice-runtime/pcm"
    const pcm = createPcmNormalizer({ sampleRate: 48000 })
    const chunks = [...pcm.push(new Float32Array(4800), 0), ...pcm.flush()]
    const session = createLongAudioSession({ recordingId: "r" })
    session.push({ type: "input", recordingId: "r", endSample: pcm.nextSample })
    session.push({ type: "gap", recordingId: "r", segmentIndex: 0, startSample: 0, endSample: pcm.nextSample, reason: "sleep" })
    console.log(JSON.stringify([chunks.reduce((bytes, chunk) => bytes + encodePcm16(chunk.samples).length, 0),
      session.finish().state, joinTranscript(["你好", "世界", "ok"])]))`])
  assert.deepEqual(JSON.parse(output), [3200, "completed", "你好世界 ok"])
})

test("the optional display entry point works from the installed package", () => {
  const output = run(process.execPath, ["--input-type=module", "-e", `
    import { formatTranscriptDisplay } from "@phil8-li/open-local-voice-runtime/display"
    console.log(formatTranscriptDisplay(["3", { text: ".14", continuity: "continuous" }]).displayText)`])
  assert.equal(output.trim(), "3.14")
})

test("hosts written for 0.1.0 and 0.2.0 compile against the installed types", () => {
  const names = readdirSync(join(root, "fixtures")).filter((name) => name.endsWith(".mts"))
  for (const name of names) copyFileSync(join(root, "fixtures", name), join(folder, name))
  run(process.execPath, [join(root, "node_modules/typescript/bin/tsc"), "--noEmit", "--strict", "--exactOptionalPropertyTypes",
    "--noUncheckedIndexedAccess", "--module", "nodenext", "--target", "es2023", "--lib", "es2023,dom", ...names])
})

test("the examples run from a copy beside the installed package", () => {
  for (const name of ["headless_stream.mjs", "fault_scenarios.mjs", "live_view.mjs"]) copyFileSync(join(root, "examples", name), join(folder, name))
  run(process.execPath, ["headless_stream.mjs", "--demo", "--json"])
  run(process.execPath, ["fault_scenarios.mjs", "--scenario", "all", "--json"])
  assert.match(run(process.execPath, ["live_view.mjs", "--demo"]), /complete/i)
})

test("the published size stays within 3% of the measured one", () => {
  const size = (name) => gzipSync(readFileSync(join(root, "dist", name)), { level: 9 }).length
  assert.ok(size("display.js") <= Math.ceil(4694 * 1.03), `display.js has ${size("display.js")} bytes`)
  assert.ok(size("index.js") <= 11145 * 1.03, `index.js has ${size("index.js")} bytes`)
  assert.ok(size("pcm.js") <= 2044 * 1.03, `pcm.js has ${size("pcm.js")} bytes`)
})
