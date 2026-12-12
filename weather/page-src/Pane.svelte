<script lang="ts">
  // The Weather plugin's pane: the warnings in force and the settings. Its layers are drawn on the map (Layers).
  // (a plugin now: it reaches MeshFu only through `meshfu`, the page interface, version 2)
  import { onMount } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import Sources from './Sources.svelte'
  import { rainKey, rainOn, startRain, stopRain, checkRain } from './rain'
  let { meshfu }: { meshfu: any } = $props()
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  const say = (t: string) => meshfu.say(t)
  const clock = (t: number) => meshfu.format.clock(t)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  const admin = meshfu.me().role === 'admin'
  let w = $state<any>(null)
  let rain = $state(rainOn(meshfu)), rainSaid = $state('')
  async function setRain(on: boolean) {
    rain = on
    localStorage.setItem(rainKey(meshfu), on ? '1' : '0')
    if (!on) { stopRain(); rainSaid = ''; return }
    startRain(meshfu)
    const s = await checkRain(meshfu)
    rainSaid = !s ? 'Your position is not known on this device, or MeshFu is dark: no warning can be worked out yet.' : s.error ? s.error : s.wet_now ? 'It is raining or snowing here now.' : s.starts ? '' : 'No rain or snow expected here in the next three hours.'
  }

  let busy = $state(false), areas = $state('')
  async function load() {
    busy = true
    const got = await attempt(() => api('/api/weather'))
    if (got) { w = got; areas = got.conf.areas.join(' ') }
    busy = false
  }
  onMount(load)
  async function save(body: object) {
    if (await attempt(() => api('/api/weather', 'PUT', body))) { say('Saved.'); await load() }
  }
  const when = (iso: string | null) => (iso ? clock(Date.parse(iso) / 1000) : '')
  // the warnings sort by anything they show, either way (the most severe first, as the server lists them)
  const SEV: Record<string, number> = { Extreme: 4, Severe: 3, Moderate: 2, Minor: 1 }
  const warnSort = sorter<any>('weather-warnings', {
    event: { label: 'Event', get: (a) => a.event },
    severity: { label: 'Severity', get: (a) => SEV[a.severity] ?? 0, kind: 'number' },
    area: { label: 'Area', get: (a) => a.area },
    ends: { label: 'Until', get: (a) => (a.ends ? Date.parse(a.ends) / 1000 : null), kind: 'time' },
    where: { label: 'Where', get: (a) => a.where },
  }, 'severity', 'desc')
  function showOnMap(a: any) {
    meshfu.map.layer('warning', { data: { type: 'FeatureCollection', features: [{ type: 'Feature', properties: {}, geometry: a.shape }] }, style: [{ type: 'fill', paint: { 'fill-color': '#c0392b', 'fill-opacity': 0.2 } }, { type: 'line', paint: { 'line-color': '#c0392b', 'line-width': 2.5 } }] })
    const ring = a.shape.type === 'Polygon' ? a.shape.coordinates[0] : a.shape.coordinates[0][0]
    const lat = ring.reduce((s: number, p: number[]) => s + p[1], 0) / ring.length, lon = ring.reduce((s: number, p: number[]) => s + p[0], 0) / ring.length
    meshfu.map.focus({ lat, lon, name: a.event })
  }
</script>

<div class="page">
  <h2>Weather</h2>
  <p class="small soft">This plugin fetches data from the internet through this server. The only data sent: the map squares of the weather maps being viewed, the key of a weather map that needs one, the place asked about for a forecast (rounded to about 1 km), and the area codes below. No node or name is sent. Without internet access, it shows what it fetched before, and nothing else.</p>

  <div class="card">
    <h3>Rain warning</h3>
    <label class="row" style="margin:0;gap:0.5em"><input type="checkbox" checked={rain} onchange={(e) => setRain(e.currentTarget.checked)} style="width:auto" /> Warn me when rain or snow is about to start where I am</label>
    <p class="small soft">For you, on this device only, while MeshFu is open. Every ten minutes this device's position (rounded to about 5 km) is sent to Open-Meteo through this server. Nothing is asked while MeshFu is dark.</p>
    {#if rainSaid}<p class="small">{rainSaid}</p>{/if}
  </div>
  <div class="card">
    <h3>Map overlays</h3>
    <p>Weather overlays are shown from "Layers" on the map: precipitation radar, precipitation in the last hour, temperature, clouds, fronts, wildfires, wind, watches and warnings, and the weather maps added below. "Weather here" on the map gives the forecast at the center of the map.</p>
    {#if w}
      <label for="wf">Forecast service</label>
      <select id="wf" value={w.conf.forecast} disabled={!admin} onchange={(e) => save({ forecast: e.currentTarget.value })}>
        <option value="open-meteo">Open-Meteo (worldwide)</option><option value="nws">US National Weather Service (United States)</option>
      </select>
      <label for="wr">Radar</label>
      <select id="wr" value={w.conf.radar} disabled={!admin} onchange={(e) => save({ radar: e.currentTarget.value })}>
        {#each Object.entries(w.radars) as [id, r]}<option value={id}>{(r as any).name}</option>{/each}
      </select>
      <p class="small soft">{w.radars[w.conf.radar].credit}. The image is at most a few minutes old and is not shown beyond zoom level {w.radars[w.conf.radar].maxzoom}.</p>
    {/if}
  </div>

  <Sources {meshfu} {admin} />

  <div class="card">
    <div class="row"><h3 class="grow">Active warnings</h3>{#if w?.alerts?.length > 1}<SortPick s={warnSort} />{/if}</div>
    {#if admin}
      <form class="row" onsubmit={(e) => { e.preventDefault(); save({ areas: areas.split(/[\s,]+/).filter(Boolean) }) }}>
        <input bind:value={areas} placeholder="Areas, for example: KS CO" aria-label="Areas" class="grow" /><button>Save areas</button>
      </form>
      <p class="small soft">Up to eight two-letter US National Weather Service state codes. Warnings are available only for the United States.</p>
    {/if}
    {#if !w}<p class="soft">{busy ? 'Loading…' : 'No data yet.'}</p>
    {:else}
      {#each w.failed || [] as f (f.area)}
        <p class="bad small"><span>Could not fetch the warnings for this area:</span> <b translate="no">{f.area}</b> <span class="soft">({f.reason})</span>
          {#if f.since}<br /><span>The warnings shown for it may be out of date. Last fetched:</span> {clock(f.since)}{/if}</p>
      {/each}
      {#if !w.failed}{#each w.problems as p}<p class="bad small">{p}</p>{/each}{/if}
      {#if !w.conf.areas.length}<p class="soft">{admin ? 'No area selected.' : 'No area selected. An administrator can select one.'}</p>
      {:else if !w.alerts.length && !w.problems.length}<p class="soft"><span>No active warnings for the selected areas:</span> <span translate="no">{w.conf.areas.join(', ')}</span></p>{/if}
      {#each warnSort.sort(w.alerts) as a (a.id)}
        <details class="alert sev-{(a.severity || '').toLowerCase()}">
          <summary><strong>{a.event}</strong> <span class="small soft">{a.severity} · {a.area}{a.ends ? ' · until ' + when(a.ends) : ''}</span><div class="small">{a.where}</div></summary>
          {#if a.headline}<p><strong>{a.headline}</strong></p>{/if}
          <p class="pre">{a.text}</p>
          {#if a.what_to_do}<p class="pre"><strong>What to do:</strong> {a.what_to_do}</p>{/if}
          {#if a.shape}<button onclick={() => showOnMap(a)}>Show area on map</button>{/if}
        </details>
      {/each}
      <p class="row small soft"><span class="grow">Updated {clock(w.t)}. Source: US National Weather Service.</span><button onclick={load} disabled={busy}>Refresh</button></p>
    {/if}
  </div>
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; max-width: 52em; }
  .alert { border-left: 5px solid var(--soft); padding: 0.4em 0.7em; margin: 0.5em 0; background: var(--bg); border-radius: 4px; }
  .alert.sev-extreme, .alert.sev-severe { border-color: var(--bad); } .alert.sev-moderate { border-color: #d35400; } .alert.sev-minor { border-color: #b7950b; }
  summary { cursor: pointer; } .pre { white-space: pre-wrap; }
</style>
