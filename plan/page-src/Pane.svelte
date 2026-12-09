<script lang="ts">
  // Plan and print, in three modes: the route planner (BRouter-Web, served by MeshFu), saved routes with guidance,
  // and the map printer by itself. A route planned in the first is saved as a route, drawn on printed maps, sent to
  // devices, and can be opened in the planner again and changed.
  // (a plugin now: it reaches MeshFu only through `meshfu`, the page interface, version 2)
  import Plan from './Plan.svelte'
  import { nav } from './nav.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  const say = (t: string) => meshfu.say(t)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }

  let about: any = $state(null), mode = $state<'planner' | 'routes' | 'printer'>('routes'), routes: any[] = $state([])
  let frame: HTMLIFrameElement | undefined = $state(), src = $state('/plan/'), editing: any = $state(null), name = $state(''), busy = $state(false)
  const can = meshfu.me().role !== 'viewer'
  async function load() { routes = (await api('/api/routes').catch(() => [])) || [] }
  api('/api/planner').then((v) => { about = v; if (v.installed && v.router) mode = 'planner' }).catch(() => (about = { installed: false }))
  load()
  const ready = $derived(!!about?.installed && !!about?.router)
  $effect(() => { if (nav.target) mode = 'routes' })           // "Route to here" from elsewhere in the app is taken up by the simple planner

  function hashOf(r: any, full: any) {
    // what brings a route back: what the planner itself said when it was saved, or else its stops and travel mode
    const stops: number[][] = full.stops || []
    const state = full.planner || (stops.length > 1 ? `lonlats=${stops.map((s) => s[0] + ',' + s[1]).join(';')}&profile=${encodeURIComponent(about?.profiles?.includes(full.profile) ? full.profile : 'trekking')}` : '')
    const mid = stops.length ? [stops.reduce((a, s) => a + s[1], 0) / stops.length, stops.reduce((a, s) => a + s[0], 0) / stops.length] : null
    return (mid ? `map=12/${mid[0].toFixed(4)}/${mid[1].toFixed(4)}/standard&` : '') + state
  }
  async function open(r: any) {
    const full = await attempt(() => api('/api/routes/' + r.id))
    if (!full) return
    editing = full; name = full.name; mode = 'planner'
    src = '/plan/?r=' + full.id + '-' + Date.now() + '#' + hashOf(r, full)       // a new address each time, so the planner loads the route afresh
  }
  function fresh() { editing = null; name = ''; src = '/plan/?n=' + Date.now() }
  async function save(asNew: boolean) {
    let hash = ''
    try { hash = frame?.contentWindow?.location.hash || '' } catch { /* the planner is still loading */ }
    if (!/lonlats=[^&]*;/.test(decodeURIComponent(hash))) return say('Set at least a start and an end in the planner first.')
    if (!name.trim()) return say('Give the route a name.')
    busy = true
    const out = await attempt(() => api('/api/routes/from-planner', 'POST', { hash, name: name.trim(), id: asNew || !editing ? undefined : editing.id }))
    busy = false
    if (out) { say(asNew || !editing ? 'Route saved.' : 'Route updated.'); editing = out; name = out.name; load() }
  }
</script>

<div class="modes">
  <div class="tabs" role="tablist">
    <button role="tab" aria-selected={mode === 'planner'} class:on={mode === 'planner'} onclick={() => (mode = 'planner')}>Route planner</button>
    <button role="tab" aria-selected={mode === 'routes'} class:on={mode === 'routes'} onclick={() => { mode = 'routes' }}>Saved routes and guidance</button>
    <button role="tab" aria-selected={mode === 'printer'} class:on={mode === 'printer'} onclick={() => (mode = 'printer')}>Map printer</button>
  </div>
  {#if mode === 'planner'}
    {#if !about}<p class="note soft">Loading…</p>
    {:else if !ready}
      <div class="note">
        <p><strong>The route planner is not set up on this server.</strong></p>
        <p class="small soft">{about.installed ? 'No routing server is configured (MESHFU_ROUTER).' : 'It needs a build of BRouter-Web in the planner folder of the data folder (planner/site), and a BRouter routing server (MESHFU_ROUTER).'} Until then, simple routes can be planned under "Saved routes and guidance", including straight-line routes that need no routing server.</p>
      </div>
    {:else}
      <div class="bar">
        <select aria-label="Saved routes" value="" onchange={(e) => { const r = routes.find((x) => String(x.id) === e.currentTarget.value); e.currentTarget.value = ''; if (r) open(r) }}>
          <option value="">Open a saved route…</option>{#each routes as r (r.id)}<option value={r.id}>{r.name}</option>{/each}</select>
        <button onclick={fresh}>New route</button>
        {#if can}
          <input bind:value={name} placeholder="Route name" maxlength="60" aria-label="Route name" translate="no" />
          {#if editing}<button class="primary" disabled={busy} onclick={() => save(false)} title="Replace the saved route with what the planner shows now">Save changes</button><button disabled={busy} onclick={() => save(true)}>Save as a new route</button>
          {:else}<button class="primary" disabled={busy} onclick={() => save(true)}>Save route</button>{/if}
        {/if}
        <span class="small soft grow">{editing ? 'Editing a saved route.' : 'A saved route can be printed on a map, sent to devices and followed.'}</span>
      </div>
      <iframe bind:this={frame} {src} title="Route planner" allow="bluetooth; serial; geolocation; clipboard-write"></iframe>
    {/if}
  {:else}
    {#key mode}<Plan {meshfu} {mode} onEdit={ready ? open : undefined} />{/key}
  {/if}
</div>

<style>
  .modes { flex: 1; display: flex; flex-direction: column; min-width: 0; min-height: 0; }
  .tabs { display: flex; gap: 0.3em; padding: 0.4em 1em 0; border-bottom: 1px solid var(--line); background: var(--panel); overflow-x: auto; }
  .tabs button { border: 0; border-bottom: 3px solid transparent; border-radius: 0; background: none; padding: 0.45em 0.8em; white-space: nowrap; }
  .tabs button.on { border-color: var(--accent); font-weight: 600; }
  .bar { display: flex; gap: 0.5em; align-items: center; padding: 0.4em 0.8em; border-bottom: 1px solid var(--line); background: var(--panel); flex-wrap: wrap; }
  .bar select, .bar input { width: auto; max-width: 16em; }
  iframe { flex: 1; border: 0; width: 100%; min-height: 0; background: #fff; }
  .note { padding: 1.2em; max-width: 44em; }
</style>
