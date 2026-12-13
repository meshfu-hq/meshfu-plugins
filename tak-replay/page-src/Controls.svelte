<script lang="ts">
  // The replay's controls: the moment (a slider over the time span), play and pause, and the speed. Shown on the
  // plugin's page and, while the replay is on the map, in the map's side panel (compact), so that a person can move
  // the moment while looking at the map.
  import { R, SPEEDS, seek, play, pause, show, when } from './replay.svelte'
  let { meshfu, compact = false }: { meshfu: any; compact?: boolean } = $props()
  const has = $derived(R.to > R.from)
</script>

<div class="ctl" class:compact>
  {#if compact}<strong>TAK replay</strong>{/if}
  <div class="at" translate="no">{has ? when(meshfu, R.at) : ''}</div>
  <input type="range" min={R.from} max={R.to} step="1" value={R.at} oninput={(e) => seek(+e.currentTarget.value)} disabled={!has} aria-label="Moment shown" />
  {#if has && !compact}<div class="ends small soft" translate="no"><span>{when(meshfu, R.from)}</span><span>{when(meshfu, R.to)}</span></div>{/if}
  <div class="buttons">
    {#if R.playing}<button onclick={pause}>Pause</button>{:else}<button class="primary" onclick={play} disabled={!has}>Play</button>{/if}
    <label class="speed">Speed <select value={R.speed} onchange={(e) => (R.speed = +e.currentTarget.value)}>{#each SPEEDS as x (x)}<option value={x}>{`${x}×`}</option>{/each}</select></label>
    {#if compact}<button onclick={() => show(false)}>Take it off the map</button>{/if}
  </div>
  {#if compact && R.error}<div class="small bad">{R.error}</div>{/if}
</div>

<style>
  .ctl { display: flex; flex-direction: column; gap: 0.4em; min-width: 0; }
  .ctl.compact { padding: 0.3em 0; }
  .at { font-weight: 600; font-variant-numeric: tabular-nums; min-height: 1.3em; }
  .ctl input[type='range'] { width: 100%; padding: 0; margin: 0; }
  .ends { display: flex; justify-content: space-between; gap: 0.6em; flex-wrap: wrap; }
  .buttons { display: flex; flex-wrap: wrap; gap: 0.5em; align-items: center; }
  .speed { display: inline-flex; gap: 0.4em; align-items: center; margin: 0; }
  .speed select { width: auto; }
</style>
