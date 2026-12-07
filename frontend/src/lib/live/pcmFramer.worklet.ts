/**
 * AudioWorklet that turns the microphone graph into 40 ms PCM16 frames at 16 kHz.
 *
 * Runs in the AudioWorkletGlobalScope (MDN: AudioWorkletProcessor, registerProcessor), which is
 * not the DOM scope: the declarations below are the few globals it uses. All arithmetic lives in
 * `pcmFramer.ts` and `resampler.ts` so vitest covers it without Web Audio.
 */
import { FRAME_SAMPLES, PcmFramer, type FrameMessage, type ProcessorOptions } from './pcmFramer';
import { StreamResampler } from './resampler';

declare class AudioWorkletProcessor {
  readonly port: MessagePort;
  constructor(options?: unknown);
}
declare function registerProcessor(
  name: string,
  processor: new (options: { processorOptions?: ProcessorOptions }) => AudioWorkletProcessor
): void;
declare const sampleRate: number;

const TARGET_RATE = 16000;

class PcmFramerProcessor extends AudioWorkletProcessor {
  private readonly framer: PcmFramer;
  private readonly resampler: StreamResampler | null;

  constructor(options: { processorOptions?: ProcessorOptions }) {
    super(options);
    const { frameSamples = FRAME_SAMPLES, inputRate = sampleRate } = options.processorOptions ?? {};
    this.framer = new PcmFramer(frameSamples);
    this.resampler = inputRate === TARGET_RATE ? null : new StreamResampler(inputRate, TARGET_RATE);
  }

  process(inputs: Float32Array[][]): boolean {
    const channel = inputs[0]?.[0];
    if (!channel) return true;
    const mono = this.resampler ? this.resampler.process(channel) : channel;
    for (const frame of this.framer.push(mono)) {
      const message: FrameMessage = {
        samples: frame.samples.buffer as ArrayBuffer,
        firstSampleIndex: frame.firstSampleIndex,
        level: frame.level,
      };
      this.port.postMessage(message, [message.samples]);
    }
    return true;
  }
}

registerProcessor('pcm-framer', PcmFramerProcessor);
