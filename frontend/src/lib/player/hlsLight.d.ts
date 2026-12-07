// hls.js ships no types for its `light` subpath export; the light build is the same API minus
// optional features (hls.js README, "Build tasks"), so it takes the main build's types.
declare module 'hls.js/light' {
  import Hls from 'hls.js';
  export default Hls;
}
