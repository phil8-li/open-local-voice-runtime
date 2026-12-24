// Microphone to exact 16 kHz samples. The audio stays in this page: nothing is stored or sent.
import { createPcmNormalizer, encodePcm16 } from "../../dist/pcm.js"

const RATE = 16000
const MAX_SECONDS = 600

/**
 * Calls onChunk({ startSample, samples }) with 16 kHz mono audio. A jump in startSample is audio that
 * the page never received. Send it as start_sample, and the runtime records a gap there.
 */
export async function startCapture({ onChunk, onLevel, onEnd }) {
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
  })
  const context = new AudioContext()
  const release = () => {
    for (const track of stream.getTracks()) track.stop()
    if (context.state !== "closed") context.close()
  }
  try {
    await context.audioWorklet.addModule(new URL("worklet.js", import.meta.url))
    await context.resume()
  } catch (error) {
    release()
    throw error
  }

  const format = { sampleRate: context.sampleRate, channels: 2 }
  let pcm = createPcmNormalizer(format)
  let pausedAt = 0
  let ended = false
  const deliver = (chunks) => chunks.forEach(onChunk)

  // Two channels always, whatever the device does: a mono source is copied to both.
  const node = new AudioWorkletNode(context, "capture", {
    numberOfOutputs: 0, channelCount: 2, channelCountMode: "explicit",
  })
  node.port.onmessage = ({ data: { planes, frame } }) => {
    if (ended) return
    deliver(pcm.push(planes, frame))
    onLevel?.(planes.reduce((peak, plane) => plane.reduce((max, value) => Math.max(max, Math.abs(value)), peak), 0))
  }
  context.createMediaStreamSource(stream).connect(node)

  // Sleep or an interruption stops the frame counter too, so only the clock knows what is missing.
  context.onstatechange = () => {
    if (ended) return
    if (context.state !== "running") pausedAt ||= Date.now()
    else if (pausedAt) {
      deliver(pcm.flush())
      const lost = Math.max(0, Math.round((Date.now() - pausedAt) * RATE / 1000))
      pcm = createPcmNormalizer({ ...format, startSample: pcm.nextSample + lost })
      pausedAt = 0
    }
  }

  function stop(reason = "stopped") {
    if (ended) return
    deliver(pcm.flush())
    ended = true
    release()
    onEnd?.(reason)
  }
  for (const track of stream.getTracks()) track.onended = () => stop("disconnected")
  return { sampleRate: context.sampleRate, stop }
}

/** One 16 kHz mono WAV. Missing audio becomes silence, so every sample keeps its time. */
export function encodeWav(chunks) {
  const last = chunks.at(-1)
  const samples = new Int16Array(last ? last.startSample + last.samples.length : 0)
  for (const chunk of chunks) samples.set(chunk.samples, chunk.startSample)
  const view = new DataView(new ArrayBuffer(44))
  const tag = (at, text) => [...text].forEach((char, i) => view.setUint8(at + i, char.charCodeAt(0)))
  tag(0, "RIFF"); view.setUint32(4, 36 + samples.length * 2, true); tag(8, "WAVEfmt ")
  view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true)
  view.setUint32(24, RATE, true); view.setUint32(28, RATE * 2, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true)
  tag(36, "data"); view.setUint32(40, samples.length * 2, true)
  return new Blob([view, encodePcm16(samples)], { type: "audio/wav" })
}

const PROBLEMS = {
  NotAllowedError: "Microphone access is blocked. Allow it for this site in the browser, then select Record.",
  NotFoundError: "No microphone found. Connect one, then select Record.",
  NotReadableError: "The microphone did not start. Close other apps that use it, then select Record.",
}
const ENDINGS = {
  stopped: "Stopped. Save the WAV, or record again to replace it.",
  disconnected: "The microphone was disconnected. Everything up to that moment is kept.",
  full: `Stopped at the limit of ${MAX_SECONDS / 60} minutes. Save the WAV, or record again to replace it.`,
}

function connect(page) {
  const element = (id) => page.getElementById(id)
  const [record, stop, save, status, level] = ["record", "stop", "save", "status", "level"].map(element)
  const seconds = new Intl.NumberFormat("en", { minimumFractionDigits: 1, maximumFractionDigits: 1 })
  let capture
  let chunks = []
  let next = 0
  let missing = 0
  let shown = 0 // Tenths of a second on the page.

  function show() {
    shown = Math.floor(next / 1600)
    element("length").textContent = `${seconds.format(next / RATE)} s`
    element("missing").textContent = !missing ? "None"
      : missing < RATE / 10 ? "Less than 0.1 s" : `${seconds.format(missing / RATE)} s`
  }

  record.onclick = async () => {
    record.disabled = save.disabled = true
    const previous = { chunks, next, missing }
    chunks = []
    next = missing = 0
    status.textContent = "Waiting for microphone access"
    try {
      capture = await startCapture({
        onChunk(chunk) {
          missing += chunk.startSample - next
          next = chunk.startSample + chunk.samples.length
          chunks.push(chunk)
          if (Math.floor(next / 1600) !== shown) show()
          if (next >= MAX_SECONDS * RATE) queueMicrotask(() => capture?.stop("full"))
        },
        onLevel: (peak) => { level.value = Math.max(level.min, 20 * Math.log10(peak || 1e-9)) },
        onEnd(reason) {
          capture = undefined
          level.value = level.min
          stop.disabled = true
          record.disabled = false
          save.disabled = !chunks.length
          status.textContent = ENDINGS[reason]
        },
      })
    } catch (error) {
      status.textContent = PROBLEMS[error.name] ?? "Recording did not start. Reload the page, then select Record."
      record.disabled = false
      ;({ chunks, next, missing } = previous) // Nothing new was recorded, so the last one stays.
      save.disabled = !chunks.length
      return
    }
    element("rate").textContent = `${capture.sampleRate.toLocaleString("en")} Hz`
    status.textContent = "Recording"
    stop.disabled = false
    stop.focus()
  }
  stop.onclick = () => {
    capture?.stop()
    record.focus()
  }
  save.onclick = () => {
    const link = page.createElement("a")
    link.href = URL.createObjectURL(encodeWav(chunks))
    link.download = "recording-16khz.wav"
    link.click()
    setTimeout(() => URL.revokeObjectURL(link.href), 10_000)
  }
}

connect(document)
