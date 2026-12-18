<script context="module" lang="ts">
  /** Fires the `seek` event of the most recently rendered stub (FilePlayer.test.ts only). */
  let fire: ((time: number) => void) | null = null;
  export function timelineSeek(time: number) {
    fire?.(time);
  }
</script>

<script lang="ts">
  // Test double for SpeakerTimeline: renders a marker and lets a test emit `seek`.
  import { createEventDispatcher } from 'svelte';
  import type { SpeakerTimelineData } from '$lib/fileDetail/speakerTimeline';

  export let timeline: SpeakerTimelineData;
  export let currentTime = 0;
  export let labelFor: (ordinal: number) => string;
  export let colorFor: (ordinal: number) => string;

  const dispatch = createEventDispatcher<{ seek: { time: number } }>();
  fire = (time) => dispatch('seek', { time });
</script>

<div
  data-testid="timeline"
  data-turns={timeline.turns.length}
  data-time={currentTime}
  data-l={labelFor(1)}
  data-c={colorFor(1)}
></div>
