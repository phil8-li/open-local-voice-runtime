// Runs on the audio thread: copy and post, nothing else.
registerProcessor("capture", class extends AudioWorkletProcessor {
  process([planes]) {
    // No planes: the source delivers nothing. The next currentFrame then shows how much is missing.
    if (planes.length) {
      const copies = planes.map((plane) => plane.slice())
      this.port.postMessage({ planes: copies, frame: currentFrame }, copies.map((copy) => copy.buffer))
    }
    return true
  }
})
