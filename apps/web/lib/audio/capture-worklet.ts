/** Mic -> 16 kHz -> exact 1,024-byte PCM16 frames. All DSP is in the pure modules; this is only the audio-thread glue.
 *  Posts {bytes, rmsDb} per 32 ms frame (transferred, not copied). */
import { Framer } from "./framer";
import { StreamResampler } from "./resampler";

class CaptureProcessor extends AudioWorkletProcessor {
  private rs = new StreamResampler(sampleRate, 16000);
  private framer = new Framer();

  process(inputs: Float32Array[][]): boolean {
    const ch = inputs[0]?.[0];
    if (!ch) return true;
    for (const f of this.framer.push(this.rs.push(ch))) {
      this.port.postMessage({ bytes: f.bytes.buffer, rmsDb: f.rmsDb }, [f.bytes.buffer]);
    }
    return true;
  }
}
registerProcessor("capture", CaptureProcessor);
