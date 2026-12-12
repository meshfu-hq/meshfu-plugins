<script lang="ts">
  // START triage tags for a mass-casualty incident: tag, color, where found, where taken. Private: only operators see
  // this; only the tag, color and places go over the mesh (private channels or one node); deleted when the incident
  // is closed.
  import { untrack } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import SendTo from './SendTo.svelte'
  import { printPatients } from './print'
  let { meshfu, v, api, attempt, reload }: { meshfu: any; v: any; api: any; attempt: any; reload: () => void } = $props()
  const clock = (t: number) => meshfu.format.clock(t)
  const COLOR: Record<string, string> = { red: 'Red: immediate', yellow: 'Yellow: delayed', green: 'Green: minor', black: 'Black: deceased or expectant' }
  const ORDER = ['red', 'yellow', 'green', 'black']
  const s = sorter<any>('teams-triage', {
    tag: { label: 'Tag', get: (p) => p.tag },
    color: { label: 'Color', get: (p) => ORDER.indexOf(p.color), kind: 'number' },
    where: { label: 'Where found', get: (p) => p.where_ },
    dest: { label: 'Taken to', get: (p) => p.dest },
    changed: { label: 'Changed', get: (p) => p.changed, kind: 'time' },
  }, 'color')
  const counts = $derived(ORDER.map((c) => [c, v.patients.filter((p: any) => p.color === c).length] as [string, number]))
  const away = $derived(v.patients.filter((p: any) => p.dest).length)

  let add = $state<any>({ tag: '', color: '', where: '', lat: '', lon: '', note: '' }), open = $state<number | null>(null), sending = $state(false), busy = $state(false)
  const cur = $derived(v.patients.find((p: any) => p.id === open) || null)
  // "Taken to" is filled in again only when another patient is opened, not on every reload (they come with each change)
  const curId = $derived(cur?.id ?? null)
  let dest = $state('')
  $effect(() => { curId; dest = untrack(() => cur?.dest || '') })
  function here(target: any) {
    if (!navigator.geolocation) { meshfu.say('This browser cannot tell where it is.'); return }
    navigator.geolocation.getCurrentPosition((p) => { target.lat = p.coords.latitude.toFixed(5); target.lon = p.coords.longitude.toFixed(5) },
      () => meshfu.say('The browser did not share its position. Browsers share it only over HTTPS and only with your permission.'), { enableHighAccuracy: true, timeout: 15000 })
  }
  async function save() {
    const out = await attempt(() => api('/api/teams/patients', 'POST', add))
    if (out) { add = { tag: '', color: '', where: '', lat: '', lon: '', note: '' }; reload() }
  }
  async function change(body: any) { if (await attempt(() => api('/api/teams/patients/' + cur.id, 'PUT', body))) reload() }
  async function send(to: any) {
    busy = true
    const out = await attempt(() => api(`/api/teams/patients/${cur.id}/send`, 'POST', to))
    busy = false
    if (out) { sending = false; meshfu.say('Sent.') }
  }
  async function remove() { if (confirm('Take this patient off the list?') && await attempt(() => api('/api/teams/patients/' + cur.id, 'DELETE'))) { open = null; reload() } }
</script>

<div class="card">
  <div class="row wrap">
    <h3 class="grow" style="margin:0">Triage (START)</h3>
    <button onclick={() => printPatients(v.incident, s.sort(v.patients))} disabled={!v.patients.length}>Print</button>
    <a href="/api/teams/patients.csv" download class:off={!v.patients.length}>Download as CSV</a>
  </div>
  <p class="small soft">Private: only operators and administrators see this list. Only the tag, the color and the places go over the mesh, never the note. The list is deleted when the incident is closed. The activity log says only that a patient was listed, changed or sent, without these details.</p>
  <div class="row wrap">{#each counts as [c, n] (c)}<span class="chip tc-{c}">{COLOR[c].split(':')[0]} <b>{n}</b></span>{/each}<span class="chip">Taken away <b>{away}</b></span></div>
</div>

<div class="card">
  <h3>Add a patient</h3>
  <div class="grid">
    <label>Tag number<input bind:value={add.tag} maxlength="16" autocapitalize="characters" /></label>
    <label>Where found<input bind:value={add.where} maxlength="60" /></label>
  </div>
  <div class="colors">{#each ORDER as c (c)}<button class="tc tc-{c}" class:picked={add.color === c} onclick={() => (add.color = c)}>{COLOR[c]}</button>{/each}</div>
  <div class="row wrap">
    <input bind:value={add.lat} placeholder="Latitude" aria-label="Latitude" style="max-width:9em" inputmode="decimal" /><input bind:value={add.lon} placeholder="Longitude" aria-label="Longitude" style="max-width:9em" inputmode="decimal" />
    <button onclick={() => here(add)}>Use this device's position</button>
  </div>
  <label class="col">Note (never a name)<input bind:value={add.note} maxlength="200" placeholder="Adult, leg injury" /></label>
  <button class="primary" onclick={save} disabled={!add.tag.trim() || !add.color}>Add</button>
</div>

<div class="card">
  {#if v.patients.length > 1}<div class="row phone"><span class="grow"></span><SortPick {s} /></div>{/if}
  {#if v.patients.length}
    <table class="pts">
      <thead><tr><SortTh {s} key="tag" /><SortTh {s} key="color" /><SortTh {s} key="where" /><SortTh {s} key="dest" /><SortTh {s} key="changed" /></tr></thead>
      <tbody>
        {#each s.sort(v.patients) as p (p.id)}
          <tr class:on={open === p.id} onclick={() => { open = open === p.id ? null : p.id; sending = false }}>
            <td translate="no"><strong>{p.tag}</strong></td><td><span class="chip tc-{p.color}">{COLOR[p.color].split(':')[0]}</span></td>
            <td translate="no">{p.where_ || '—'}</td><td translate="no">{p.dest || '—'}</td><td>{clock(p.changed)}</td>
          </tr>
        {/each}
      </tbody>
    </table>
  {:else}<p class="soft">No patients listed.</p>{/if}
</div>

{#if cur}
  <div class="card">
    <div class="row wrap"><h3 class="grow" style="margin:0">Tag <span translate="no">{cur.tag}</span></h3><button class="danger" onclick={remove}>Remove from list</button></div>
    {#if cur.note}<p translate="no">{cur.note}</p>{/if}
    {#if cur.lat != null}<button class="link" onclick={() => meshfu.map.focus({ lat: cur.lat, lon: cur.lon, name: cur.tag })}>Show on the map</button>{/if}
    <div class="colors">{#each ORDER as c (c)}<button class="tc tc-{c}" class:picked={cur.color === c} onclick={() => change({ color: c })}>{COLOR[c]}</button>{/each}</div>
    <div class="row wrap"><input bind:value={dest} maxlength="60" placeholder="Taken to (hospital, treatment area)" aria-label="Taken to" style="max-width:20em" /><button onclick={() => change({ dest })} disabled={dest === (cur.dest || '')}>Save</button></div>
    {#if !sending}<button onclick={() => (sending = true)} disabled={!v.can.send}>Send over the mesh…</button>
    {:else}<SendTo radios={v.radios || []} privateOnly={true} {busy} go={send} cancel={() => (sending = false)} />{/if}
  </div>
{/if}

<style>
  .wrap { flex-wrap: wrap; } .off { pointer-events: none; opacity: 0.5; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(13em, 1fr)); gap: 0.5em; } .grid label, .col { display: flex; flex-direction: column; gap: 0.2em; margin: 0.4em 0; }
  .colors { display: grid; grid-template-columns: repeat(auto-fill, minmax(10em, 1fr)); gap: 0.4em; margin: 0.5em 0; }
  .tc { padding: 0.7em 0.5em; font-weight: 600; border: 3px solid transparent; } .tc.picked { border-color: var(--ink); outline: 2px solid var(--bg); }
  .tc-red { background: #dc2626 !important; color: #fff !important; } .tc-yellow { background: #eab308 !important; color: #000 !important; }
  .tc-green { background: #16a34a !important; color: #fff !important; } .tc-black { background: #111827 !important; color: #fff !important; }
  .pts { width: 100%; border-collapse: collapse; } .pts td, .pts :global(th) { padding: 0.35em 0.4em; border-top: 1px solid var(--line); text-align: left; }
  .pts tbody tr { cursor: pointer; } .pts tr.on td { background: color-mix(in srgb, var(--accent) 14%, transparent); }
  .link { border: 0; background: none; padding: 0; color: var(--accent); text-decoration: underline dotted; cursor: pointer; }
  .phone { display: none; }
  @media (max-width: 640px) { .phone { display: flex; } .pts thead { display: none; } .pts tr { display: block; border-top: 1px solid var(--line); padding: 0.3em 0; } .pts td { display: inline-block; border: 0; } }
</style>
