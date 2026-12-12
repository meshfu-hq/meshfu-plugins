<script lang="ts">
  // The Wardrive plugin's pane: start and stop a session, see what was logged, show it on the map, export it.
  // (a plugin now: it reaches MeshFu only through `meshfu`, the page interface, version 2)
  import { onMount, onDestroy } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const api = (p: string, m = 'GET', b?: any) => meshfu.api(p, m, b)
  const say = (t: string) => meshfu.say(t)
  const clock = (t: number) => meshfu.format.clock(t), dist = (m: number) => meshfu.format.dist(m)
  async function attempt(fn: () => Promise<any>) { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  let heatOn = $state(meshfu.map.heatShown('coverage'))

  let w = $state<any>(null), name = $state('')
  const can = meshfu.me().role !== 'viewer'
  // the sessions sort by anything they show, either way (newest last packet first, as the server lists them)
  const sessSort = sorter<any>('wardrive-sessions', {
    name: { label: 'Name', get: (x) => x.session },
    first: { label: 'Start', get: (x) => x.first, kind: 'time' },
    last: { label: 'End', get: (x) => x.last, kind: 'time' },
    points: { label: 'Packets', get: (x) => x.points, kind: 'number' },
    nodes: { label: 'Nodes', get: (x) => x.nodes, kind: 'number' },
    km: { label: 'Distance', get: (x) => x.km, kind: 'number' },
    snr: { label: 'Average SNR', get: (x) => x.snr, kind: 'number' },
  }, 'last')
  async function load() { w = (await attempt(() => api('/api/wardrive'))) || w }
  onMount(load)
  const timer = setInterval(() => { if (w?.on) load() }, 10000)
  const off = meshfu.on('changed', () => load())             // taken away when the pane closes
  onDestroy(() => { clearInterval(timer); if (typeof off === 'function') off() })
  async function flip() {
    const out = await attempt(() => api('/api/wardrive', 'POST', { on: !w.on, name }))
    if (out) { w = out; name = ''; say(out.on ? 'Session started.' : 'Session stopped.') }
  }
  async function show(session: string) {
    const data = await attempt(() => api('/api/wardrive/points?session=' + encodeURIComponent(session)))
    if (!data) return
    meshfu.map.layer('session', { data, style: { type: 'circle', paint: { 'circle-radius': 5, 'circle-color': ['coalesce', ['get', 'color'], '#888888'], 'circle-stroke-color': '#fff', 'circle-stroke-width': 1 } } })
    meshfu.map.control('session', { title: 'Wardrive: ' + session, rows: [['SNR 5 dB or better', 'green'], ['0 to 5 dB', 'light green'], ['−7 to 0 dB', 'orange'], ['below −7 dB', 'red']] })
    const f = data.features[0]
    if (f) meshfu.map.focus({ lat: f.geometry.coordinates[1], lon: f.geometry.coordinates[0], name: session })
  }
  async function remove(session: string) {
    if (!confirm(`Delete the session "${session}" and its logged points?`)) return
    w = (await attempt(() => api('/api/wardrive?session=' + encodeURIComponent(session), 'DELETE'))) || w
  }
</script>

<div class="page">
  <h2>Wardrive</h2>
  <p class="small soft">While a session runs, every packet heard is logged with this server's position at that moment and how strongly it was heard. Move the server along a route to map where the mesh reaches. Receive only: nothing is transmitted.</p>
  {#if w}
    <div class="card">
      <div class="row">
        <span class="lamp" class:on={w.on}></span>
        <strong class="grow">{w.on ? `Recording: ${w.session}` : 'Not recording'}</strong>
        {#if can}
          {#if !w.on}<input bind:value={name} placeholder="Session name (optional)" maxlength="60" style="max-width:16em" aria-label="Session name" />{/if}
          <button class="primary" onclick={flip}>{w.on ? 'Stop' : 'Start session'}</button>
        {/if}
      </div>
      {#if w.on}<p class="small soft"><span>{`Started ${clock(w.since)}.`}</span>{#if w.skipped} <span>{w.skipped === 1 ? 'One packet was not logged because the server had no fresh position.' : `${w.skipped} packets were not logged because the server had no fresh position.`}</span>{/if}</p>{/if}
      {#if !w.has_position}<p class="bad small">This server has no fresh position, so nothing can be logged. Enable a position source (GPS, modem or a radio's GPS) under the location button on the top bar. A fixed location logs every packet at the same place.</p>{/if}
    </div>
    <div class="card">
      <div class="row"><h3 class="grow" style="margin:0">Sessions</h3>{#if w.sessions.length}<SortPick s={sessSort} />{/if}</div>
      {#each sessSort.sort(w.sessions) as s (s.session)}
        <div class="row line">
          <div class="grow"><strong>{s.session}</strong>
            <div class="small soft">{`${clock(s.first)} to ${clock(s.last)} · ${s.points === 1 ? '1 packet' : s.points.toLocaleString('en-US') + ' packets'} · ${s.nodes === 1 ? '1 node' : s.nodes + ' nodes'} · ${dist(s.km * 1000)}${s.snr != null ? ` · average SNR ${s.snr} dB` : ''}`}</div></div>
          <button onclick={() => show(s.session)}>Show on map</button>
          <a class="button" href={'/api/wardrive/points?format=csv&session=' + encodeURIComponent(s.session)} download={'wardrive-' + s.session.replace(/[^A-Za-z0-9_-]+/g, '_') + '.csv'}>CSV</a>
          <a class="button" href={'/api/wardrive/points?session=' + encodeURIComponent(s.session)} download={'wardrive-' + s.session.replace(/[^A-Za-z0-9_-]+/g, '_') + '.geojson'}>GeoJSON</a>
          {#if can}<button class="danger" onclick={() => remove(s.session)}>Delete</button>{/if}
        </div>
      {:else}<p class="soft">No sessions yet.</p>{/each}
    </div>
    <div class="card">
      <h3>Coverage heatmap</h3>
      <p class="small soft">Draws every logged point from all sessions as a heatmap on the map, weighted by signal quality. It can also be shown or hidden under Layers on the map.</p>
      <label class="row check"><input type="checkbox" checked={heatOn} onchange={(e) => { heatOn = e.currentTarget.checked; meshfu.map.showHeat(heatOn ? 'coverage' : null) }} /> Show the coverage heatmap on the map</label>
      <p class="small"><button onclick={() => { meshfu.map.remove('session'); meshfu.map.uncontrol('session') }}>Clear the session shown on the map</button></p>
      <p class="small soft">Point colors on the map: green SNR 5 dB or better, light green 0 to 5, orange −7 to 0, red below −7.</p>
    </div>
  {:else}<p class="soft">Loading…</p>{/if}
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; max-width: 60em; }
  .lamp { width: 0.9em; height: 0.9em; border-radius: 50%; background: var(--soft); } .lamp.on { background: var(--bad); box-shadow: 0 0 6px var(--bad); }
  .line { padding: 0.4em 0; border-bottom: 1px solid var(--line); flex-wrap: wrap; }
  .button { border: 1px solid var(--line); border-radius: 6px; padding: 0.35em 0.7em; text-decoration: none; color: var(--ink); background: var(--panel); }
  .check { color: var(--ink); } .check input { width: auto; }
</style>
