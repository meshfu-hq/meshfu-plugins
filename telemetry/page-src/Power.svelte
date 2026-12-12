<script lang="ts">
  // Power forecast (server/power.py): each node's battery tonight, from its own night drain, and tomorrow's sunshine
  // where the Weather plugin is on. Sorted by any column; on a phone the rows stack.
  import { onMount } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const F = meshfu.format
  let v = $state<any>(null)
  onMount(async () => { v = await meshfu.api('/api/telemetry/power').catch((e: any) => { meshfu.say(e?.message || String(e)); return null }) })
  const STATE: Record<string, string> = { dark: 'Likely to go dark tonight', low: 'Low by morning', ok: 'Enough until morning', unknown: 'Not known', powered: 'On outside power' }
  const RANK: Record<string, number> = { dark: 0, low: 1, ok: 2, unknown: 3, powered: 4 }
  const WHY: Record<string, string> = { no_position: 'No position: allow rough node positions or the home base under Plugin manager, Telemetry.', no_night: 'Not enough night readings yet.', no_readings: 'No readings.', polar: 'The sun does not rise high enough there these days.' }
  const sort = sorter<any>('telemetry-power', {
    name: { label: 'Node', get: (r) => r.name },
    battery: { label: 'Battery now', get: (r) => r.battery, kind: 'number' },
    drain: { label: 'Drain at night', get: (r) => r.drain_per_h, kind: 'number' },
    left: { label: 'When the sun charges', get: (r) => r.at_sunrise, kind: 'number' },
    state: { label: 'Tonight', get: (r) => RANK[r.state] ?? 5, kind: 'number' },
    sun: { label: 'Sun tomorrow', get: (r) => r.tomorrow?.share, kind: 'number' },
  }, 'state')
  const rows = $derived(sort.sort(v?.nodes || []))
  const pct = (n: number | null | undefined) => (n === null || n === undefined ? '' : `${Math.round(n)}%`)
</script>

<div class="card">
  <div class="row"><h3 class="grow" style="margin:0">Power forecast</h3><span class="phone"><SortPick s={sort} /></span></div>
  <p class="small soft">Each node's battery when the sun is next high enough to charge, from how fast it drained on the last nights. Charge still to come today is left out, so the figure errs low. A guide for planning: the node's real use and panel are not known.</p>
  {#if !v}<p class="soft">Loading…</p>
  {:else if !rows.length}<p class="soft">No node has reported its battery in the last six hours.</p>
  {:else}
    <table class="small">
      <thead><tr><SortTh s={sort} key="name" /><SortTh s={sort} key="battery" /><SortTh s={sort} key="drain" /><SortTh s={sort} key="left" /><SortTh s={sort} key="state" />{#if v.weather}<SortTh s={sort} key="sun" />{/if}</tr></thead>
      <tbody>
        {#each rows as r (r.radio_id + r.node_id)}
          <tr class={r.state}>
            <td data-l="Node"><strong>{r.name}</strong>{#if r.position === 'home'}<div class="soft">Sun times at the home base.</div>{/if}</td>
            <td data-l="Battery now">{pct(r.battery)}</td>
            <td data-l="Drain at night">{r.drain_per_h !== null && r.drain_per_h !== undefined ? `${r.drain_per_h}% an hour` : ''}</td>
            <td data-l="When the sun charges">{pct(r.at_sunrise)}{#if r.useful_at}<div class="soft">{F.clock(r.useful_at)}</div>{/if}</td>
            <td data-l="Tonight"><span class="st">{STATE[r.state] || r.state}</span>{#if r.why}<div class="soft">{WHY[r.why] || ''}</div>{/if}{#if r.dark_at}<div class="soft">{`Empty about ${F.clock(r.dark_at)}.`}</div>{/if}</td>
            {#if v.weather}<td data-l="Sun tomorrow">{r.tomorrow ? `${Math.round(r.tomorrow.share * 100)}% of the last three days` : ''}</td>{/if}
          </tr>
        {/each}
      </tbody>
    </table>
    {#if !v.weather}<p class="small soft">With the Weather plugin enabled, tomorrow's sunshine is shown beside each node.</p>{/if}
  {/if}
</div>

<style>
  table { width: 100%; border-collapse: collapse; } td { padding: 0.3em 0.4em; border-top: 1px solid var(--line); vertical-align: top; }
  tr.dark .st { color: var(--bad, #c62828); font-weight: 600; } tr.low .st { color: var(--warn, #b26a00); font-weight: 600; }
  .phone { display: none; }
  @media (max-width: 640px) {
    .phone { display: inline; } thead { display: none; } tr { display: block; border-top: 1px solid var(--line); padding: 0.3em 0; }
    td { display: flex; flex-wrap: wrap; gap: 0 0.5em; border: 0; padding: 0.1em 0; } td::before { content: attr(data-l); min-width: 8.5em; color: var(--soft); }
    td > div { flex-basis: 100%; padding-left: 9em; }
  }
</style>
