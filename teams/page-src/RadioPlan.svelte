<script lang="ts">
  // The ICS-205 radio plan: a row for each channel of MeshFu's radios (frequencies to fill in: MeshFu does not read
  // them from every kind of radio), the channels of a handheld list with their frequencies and tones, and rows typed
  // in. Each row is a card, so it fits a phone; "Put in order" sorts the rows by any column, and that order prints.
  import { compare } from '../../lib/sorting.svelte'
  import { print205 } from './print'
  let { v, staff, api, attempt, reload, incident = null }: { v: any; staff: boolean; api: any; attempt: any; reload: () => void; incident?: any } = $props()
  const inc = $derived(incident || v.incident)
  const live = $derived(!incident)
  const COLS: [string, string][] = [['zone', 'Zone or group'], ['ch', 'Ch #'], ['function', 'Function'], ['name', 'Channel name or talkgroup'], ['assignment', 'Assignment'],
    ['rx', 'RX freq (N or W)'], ['rx_tone', 'RX tone or NAC'], ['tx', 'TX freq (N or W)'], ['tx_tone', 'TX tone or NAC'], ['mode', 'Mode (A, D or M)'], ['remarks', 'Remarks']]
  const blank = () => Object.fromEntries(COLS.map(([k]) => [k, ''])) as any
  let plan = $state<any>(null), dirty = $state(false), hh = $state(''), order = $state('')
  $effect(() => { const p = inc?.plan || {}; if (!dirty) plan = { rows: (p.rows || []).map((r: any) => ({ ...r })), special: p.special || '', prepared_by: p.prepared_by || '', prepared_position: p.prepared_position || '' } })
  const touch = () => (dirty = true)
  async function fill(handhelds = '') {
    const rows = await attempt(() => api('/api/teams/plan-rows' + (handhelds ? '?handhelds=' + encodeURIComponent(handhelds) : '')))
    if (!rows) return
    const fromHh = handhelds ? rows.filter((r: any) => r.mode === 'A') : rows
    const key = (r: any) => [r.zone, r.ch, r.name].join('|')
    const have = new Set(plan.rows.map(key))
    plan.rows = [...plan.rows, ...fromHh.filter((r: any) => !have.has(key(r)))]
    touch()
  }
  function sortRows(how: string) {
    if (!how) return
    const [k, d] = how.split(':')
    plan.rows = [...plan.rows].sort((a: any, b: any) => (d === 'desc' ? -1 : 1) * compare(a[k], b[k]))
    order = ''; touch()
  }
  function move(n: number, by: number) { const r = [...plan.rows]; const [x] = r.splice(n, 1); r.splice(Math.max(0, Math.min(r.length, n + by)), 0, x); plan.rows = r; touch() }
  async function save() { if (await attempt(() => api('/api/teams/incidents/' + inc.id, 'PUT', { plan }))) { dirty = false; reload() } }
</script>

{#if plan}
<div class="card">
  <div class="row wrap">
    <h3 class="grow" style="margin:0">Radio plan (ICS-205)</h3>
    <button onclick={() => print205(dirty ? { ...inc, plan } : inc)}>Print</button>
  </div>
  {#if staff && live}
    <div class="row wrap" style="margin-top:0.5em">
      <button onclick={() => fill()}>Add MeshFu's radios and channels</button>
      {#if v.handhelds?.length}<select bind:value={hh} style="width:auto" aria-label="Handheld list"><option value="">Handheld list…</option>{#each v.handhelds as l (l.id)}<option value={l.id}>{l.name}</option>{/each}</select><button onclick={() => fill(hh)} disabled={!hh}>Add its channels</button>{/if}
      <button onclick={() => { plan.rows = [...plan.rows, blank()]; touch() }}>Add a row</button>
      {#if plan.rows.length > 1}<label class="ordby small">Put in order by <select bind:value={order} onchange={() => sortRows(order)}><option value="">…</option>{#each COLS as [k, w] (k)}<option value={k + ':asc'}>{w}</option><option value={k + ':desc'}>{w}, reversed</option>{/each}</select></label>{/if}
    </div>
    <p class="small soft">MeshFu's radios come without frequencies: fill them in from each radio's settings. Keys are never printed.</p>
  {/if}
  {#each plan.rows as r, n (n)}
    <div class="prow">
      {#each COLS as [k, w] (k)}<label class:wide={k === 'remarks' || k === 'name'}><span>{w}</span><input bind:value={r[k]} oninput={touch} maxlength={k === 'remarks' ? 120 : 40} disabled={!staff || !live} /></label>{/each}
      {#if staff && live}<div class="row rowacts"><button class="mini" onclick={() => move(n, -1)} disabled={n === 0} aria-label="Move up">↑</button><button class="mini" onclick={() => move(n, 1)} disabled={n === plan.rows.length - 1} aria-label="Move down">↓</button><button class="mini" onclick={() => { plan.rows = plan.rows.filter((_: any, k: number) => k !== n); touch() }}>Remove</button></div>{/if}
    </div>
  {:else}<p class="soft">No channels in the plan yet.</p>{/each}
  <label class="col">Special instructions<textarea bind:value={plan.special} oninput={touch} rows="3" maxlength="2000" disabled={!staff || !live}></textarea></label>
  <div class="grid">
    <label>Prepared by (Communications Unit Leader)<input bind:value={plan.prepared_by} oninput={touch} maxlength="60" disabled={!staff || !live} /></label>
    <label>Position or title<input bind:value={plan.prepared_position} oninput={touch} maxlength="60" disabled={!staff || !live} /></label>
  </div>
  {#if staff && live}<div class="row wrap bar"><span class="grow small soft">{dirty ? 'Not saved yet.' : ''}</span><button onclick={() => { dirty = false; reload() }} disabled={!dirty}>Discard changes</button><button class="primary" onclick={save} disabled={!dirty}>Save</button></div>{/if}
</div>
{/if}

<style>
  .wrap { flex-wrap: wrap; } .ordby { display: flex; flex-wrap: wrap; align-items: center; gap: 0.3em; margin: 0; } .ordby select { width: auto; max-width: 100%; }
  .prow { display: grid; grid-template-columns: repeat(auto-fill, minmax(8.5em, 1fr)); gap: 0.3em 0.5em; padding: 0.5em 0; border-top: 1px solid var(--line); }
  .prow label { display: flex; flex-direction: column; font-size: 0.85em; } .prow label span { color: var(--soft); } .prow .wide { grid-column: span 2; }
  .rowacts { grid-column: 1 / -1; justify-content: flex-end; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(13em, 1fr)); gap: 0.5em; } .grid label, .col { display: flex; flex-direction: column; gap: 0.2em; margin-top: 0.5em; }
  .bar { position: sticky; bottom: 0; background: var(--panel, var(--bg)); padding: 0.5em 0; }
  @media (max-width: 400px) { .prow .wide { grid-column: 1 / -1; } }
</style>
