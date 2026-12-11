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
  // the route planner fetched and run here with one press (BRouter-Web, BRouter, a Java runtime, routing data)
  const admin = meshfu.me().role === 'admin'
  let eng: any = $state(null), engTimer: any = null, km = $state(100)
  const working = () => eng?.job && !['done', 'failed'].includes(eng.job.step)
  async function engLoad() {
    eng = await api('/api/planner/engine').catch(() => null)
    clearTimeout(engTimer)
    if (working()) engTimer = setTimeout(engLoad, 1500)
    else if (eng?.job?.step === 'done' && !ready) { about = await api('/api/planner').catch(() => about); if (about?.installed && about?.router) mode = 'planner' }
  }
  engLoad()
  // what it may do changes in the Plugin manager: look again when told, when the planner's tab is opened, and when
  // this window comes back into view, so the button never stays grey from an earlier look
  $effect(() => {
    const off = meshfu.on('granted', () => engLoad())
    const back = () => { if (document.visibilityState === 'visible') engLoad() }
    window.addEventListener('focus', back); document.addEventListener('visibilitychange', back)
    return () => { off?.(); window.removeEventListener('focus', back); document.removeEventListener('visibilitychange', back); clearTimeout(engTimer) }
  })
  const allow = () => meshfu.open({ permissions: true })        // the Plugin manager, at this plugin's permissions
  async function getPlanner() { if (await attempt(() => api('/api/planner/install', 'POST', { km }))) engLoad() }
  async function moreArea() { if (await attempt(() => api('/api/planner/area', 'POST', { km }))) engLoad() }
  const mb = (n: number) => (n >= 1073741824 ? (n / 1073741824).toFixed(1) + ' GB' : Math.max(1, Math.round(n / 1048576)) + ' MB')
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
    <button role="tab" aria-selected={mode === 'planner'} class:on={mode === 'planner'} onclick={() => { mode = 'planner'; engLoad() }}>Route planner</button>
    <button role="tab" aria-selected={mode === 'routes'} class:on={mode === 'routes'} onclick={() => { mode = 'routes' }}>Saved routes and guidance</button>
    <button role="tab" aria-selected={mode === 'printer'} class:on={mode === 'printer'} onclick={() => (mode = 'printer')}>Map printer</button>
  </div>
  {#if mode === 'planner'}
    {#if !about}<p class="note soft">Loading…</p>
    {:else if !ready}
      <div class="note">
        <p><strong>The route planner is not set up on this server.</strong></p>
        {#if admin}
          <p class="small soft">One press fetches everything it needs and runs it on this server: the planner page (BRouter-Web), the route engine (BRouter) with a Java runtime for it (about 65 MB together), and the routing data for the area around the home base (about 30 to 400 MB for each 5-degree square, from brouter.de). After that it works with no internet.</p>
          <div class="row"><label class="small">Area around the home base <select bind:value={km} style="width:auto"><option value={50}>50 km</option><option value={100}>100 km</option><option value={250}>250 km</option><option value={500}>500 km</option></select></label>
            <button class="primary" onclick={getPlanner} disabled={working() || !!eng?.missing?.length || eng?.dark}>{working() ? 'Installing…' : 'Get the route planner'}</button></div>
          {#if eng?.missing?.length}<div class="small bad">Plan and print needs these first:<ul>{#each eng.missing as m}<li>{m}</li>{/each}</ul></div>
            <div class="row"><button onclick={allow}>Allow them…</button><span class="small soft">In the Plugin manager: Plan and print, Permissions…</span></div>{/if}
          {#if eng?.dark}<p class="small bad">MeshFu is dark, so nothing is downloaded.</p>{/if}
          {#if eng?.job && eng.job.step !== 'done'}<p class="small {eng.job.step === 'failed' ? 'bad' : ''}">{eng.job.step === 'failed' ? 'It did not finish: ' + eng.job.error : eng.job.step + (eng.job.total ? ` ${Math.round((100 * eng.job.done) / eng.job.total)}% of ${mb(eng.job.total)}` : eng.job.done ? ` ${mb(eng.job.done)}` : '…')}</p>{/if}
          <p class="small soft">{eng?.credit || ''}. The programs are fixed versions, each checked before it is used.</p>
        {:else}<p class="small soft">An administrator can set it up with one press, here.</p>{/if}
        <p class="small soft">Until then, simple routes can be planned under "Saved routes and guidance", including straight-line routes that need no routing server.</p>
      </div>
    {:else}
      {#if admin && eng && !eng.can_route}<p class="small bad" style="margin:0 0 0.4em">Routes cannot be made until Plan and print may reach the route engine (open network connections through this server). <button onclick={allow}>Allow it…</button></p>{/if}
      {#if admin && eng?.installed}
        <details class="small soft" style="margin:0 0 0.4em"><summary>Routing data on this server: {eng.segments.map((x: any) => x.name.replace('.rd5', '')).join(', ')} ({mb(eng.segments.reduce((a: number, x: any) => a + x.bytes, 0))})</summary>
          <div class="row" style="margin-top:0.3em"><label>Add the area around the home base to <select bind:value={km} style="width:auto"><option value={100}>100 km</option><option value={250}>250 km</option><option value={500}>500 km</option><option value={1000}>1,000 km</option></select></label>
            <button onclick={moreArea} disabled={working()}>{working() ? 'Downloading…' : 'Add'}</button></div>
          {#if eng?.job && eng.job.step !== 'done'}<p class="{eng.job.step === 'failed' ? 'bad' : ''}">{eng.job.step === 'failed' ? 'It did not finish: ' + eng.job.error : eng.job.step + (eng.job.total ? ` ${Math.round((100 * eng.job.done) / eng.job.total)}%` : '…')}</p>{/if}
          <p>{eng.credit}.</p></details>
      {/if}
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
