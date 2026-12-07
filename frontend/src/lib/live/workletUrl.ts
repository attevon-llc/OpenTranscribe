/**
 * URL of the PCM framer worklet module, built and hashed by Vite.
 *
 * `?worker&url` makes Vite bundle the module (its imports and TypeScript included) as a
 * separate ES-format chunk and give back its URL (Vite docs, "Features > Web Workers"; the
 * project sets `worker.format: 'es'`). The file is served from the page's own origin, which is
 * what `script-src 'self'` allows; no `blob:` or inline code is involved.
 */
import workletUrl from './pcmFramer.worklet.ts?worker&url';

export default workletUrl;
