<script lang="ts">
  // The Hazards to TAK plugin's pane: the area, each source with its switch, pace and state, and one list of everything
  // shown on the TAK devices' maps. Viewers read, operators fetch now, administrators change the settings.
  // (a plugin: it reaches MeshFu only through `meshfu`, the page interface, version 2)
  import { onMount, onDestroy } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import Hint from '../../lib/Hint.svelte'
  let { meshfu }: { meshfu: any } = $props()
  // (`meshfu` is handed over once and never replaced, so reading it here once is right)
  // svelte-ignore state_referenced_locally
  const F = meshfu.format
  const say = (t: string) => meshfu.say(t)
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  // svelte-ignore state_referenced_locally
  const role = meshfu.me().role, admin = role === 'admin', operator = admin || role === 'operator'
  // svelte-ignore state_referenced_locally
  const imperial = meshfu.prefs().units === 'imperial'

  let v = $state<any>(null), failed = $state('')
  // what an administrator is typing: filled from the server at the start and after each save, never while typing
  let area = $state<any>({ mode: 'around', km: 150, w: '', s: '', e: '', n: '' }), most = $state<any>(200), edit = $state<Record<string, any>>({}), busy = $state('')
  function fill(view: any) {
    const a = view.conf.area, b = a.box || ['', '', '', '']
    area = { mode: a.mode, km: a.km, w: b[0], s: b[1], e: b[2], n: b[3] }
    most = view.conf.most
    edit = Object.fromEntries(view.sources.map((s: any) => [s.id, { ...s.conf }]))
  }
  async function load(first = false) {
    try { const got = await api('/api/tak-hazards'); v = got; failed = ''; if (first) fill(got) } catch (e: any) { if (first) failed = e?.message || String(e) }
  }
  let stop: (() => void) | undefined, timer: ReturnType<typeof setInterval>
  onMount(() => { load(true); stop = meshfu.on('changed', () => load()); timer = setInterval(() => load(), 30000) })
  onDestroy(() => { stop?.(); clearInterval(timer) })

  const given = (x: any) => x !== '' && x != null
  async function saveArea() {
    const body: any = { most: Number(most), area: { mode: area.mode, km: Number(area.km) } }
    const edge = (x: any) => (given(x) ? Number(x) : null)          // an edge left empty is refused by the server, never read as 0
    if ([area.w, area.s, area.e, area.n].some(given)) body.area.box = { w: edge(area.w), s: edge(area.s), e: edge(area.e), n: edge(area.n) }
    else if (area.mode !== 'box') body.area.box = null
    const out = await attempt<any>(() => api('/api/tak-hazards', 'PUT', body))
    if (out) { v = out; fill(out); say('Saved.') }
  }
  async function enable(s: any, on: boolean) {
    const out = await attempt<any>(() => api('/api/tak-hazards', 'PUT', { sources: { [s.id]: { on } } }))
    if (out) { v = out; edit[s.id].on = on; say(on ? 'Enabled.' : 'Disabled.') }
  }
  async function saveSource(s: any) {
    const c = edit[s.id], body: any = {}
    if ('minutes' in c) body.minutes = Number(c.minutes)
    if ('feed' in c) body.feed = c.feed
    if ('here' in c) body.here = !!c.here
    if ('keep' in c) body.keep = Number(c.keep)
    const out = await attempt<any>(() => api('/api/tak-hazards', 'PUT', { sources: { [s.id]: body } }))
    if (out) { v = out; edit[s.id] = { ...out.sources.find((x: any) => x.id === s.id).conf }; say('Saved.') }
  }
  async function fetchNow(id = '') {
    busy = id || 'all'
    const out = await attempt<any>(() => api('/api/tak-hazards/fetch', 'POST', id ? { source: id } : {}))
    busy = ''
    if (!out) return
    v = out.view
    say(out.fetched.length ? 'Fetched.' : out.waiting.length ? 'Too soon to fetch again. Each source shows when it can be fetched again.' : 'Nothing was fetched.')
  }

  const STATE: Record<string, string> = { off: 'Disabled', dark: 'Paused while MeshFu is dark', waiting: 'Waiting for the first fetch', ok: 'Enabled', problem: 'Problem' }
  const ABOUT: Record<string, string> = {
    weather: 'Warnings, watches and advisories in force, fetched by state. Those with an outline are drawn in the color of their severity.',
    quakes: 'Earthquakes inside the area, as markers with magnitude, depth and time. The list is fetched whole, so the service learns nothing about the area.',
    fires: 'Outlines of current wildfires and prescribed fires, with each fire\'s name and size.',
    gauges: 'River gauges inside the area, as markers with the latest stage and flow. A reading is not a flood warning.',
    radio: 'Alerts that this server\'s weather radio receiver decodes, as a marker at this server\'s position until they end. Nothing is fetched for these.',
  }
  const SHAPE: Record<string, string> = { outline: 'Drawing', marker: 'Marker', '': 'Not on the map' }
  const ORDER = ['weather', 'quakes', 'fires', 'gauges', 'radio']
  // the sources sort by anything shown of them; their own order is the one they are listed in here
  const sourceSort = sorter<any>('tak-hazards-sources', {
    order: { label: 'Default order', get: (s) => ORDER.indexOf(s.id), kind: 'order' },
    name: { label: 'Source', get: (s) => s.name },
    on: { label: 'Enabled', get: (s) => s.conf.on, kind: 'flag' },
    fetched: { label: 'Last fetched', get: (s) => s.fetched, kind: 'time' },
    shown: { label: 'Shown', get: (s) => s.shown, kind: 'number' },
    problem: { label: 'With a problem', get: (s) => s.problems.length > 0, kind: 'flag' },
  }, 'order')
  const thingSort = sorter<any>('tak-hazards-things', {
    name: { label: 'What', get: (t) => t.name },
    kind: { label: 'Kind', get: (t) => t.kind },
    km: { label: 'Distance', get: (t) => t.km, kind: 'number' },
    since: { label: 'Since', get: (t) => t.since, kind: 'time' },
    until: { label: 'Until', get: (t) => t.until, kind: 'time' },
  }, 'km')
  // "Fetch now" asks a source no more often than the source may be fetched: `next` is when it may be asked again
  const anyFree = $derived(!!v?.sources.some((s: any) => s.conf.on && s.host && !s.next))
</script>

<div class="page">
  <h2>Hazards to TAK</h2>
  {#if failed}<p class="bad">{failed}</p>
  {:else if !v}<p class="soft">Loading…</p>
  {:else}
    <p class="small soft">Shows current hazards on the maps of the TAK devices connected to this server, from public United States sources. Every source starts disabled, each is fetched only while it is enabled, and nothing is fetched while MeshFu is dark.</p>
    {#if v.dark}<div class="card warn small"><strong>MeshFu is dark: nothing is fetched, and TAK devices are not served.</strong></div>{/if}

    <div class="card">
      <h3>Area</h3>
      <div class="col">
        <label class="row check"><input type="radio" name="hz-area" value="around" bind:group={area.mode} disabled={!admin} style="width:auto" /> Within a distance of this server</label>
        <label class="row wrap indent">Distance limit (km) <input type="number" min={v.limits.km[0]} max={v.limits.km[1]} bind:value={area.km} disabled={!admin} style="width:6em" />{#if imperial}<span class="soft small" translate="no">{F.dist(Number(area.km || 0) * 1000)}</span>{/if}</label>
        <label class="row check"><input type="radio" name="hz-area" value="box" bind:group={area.mode} disabled={!admin} style="width:auto" /> Inside a rectangle<Hint text="Its edges in degrees: west and east from -180 to 180 (west of Greenwich is negative), south and north from -90 to 90. No position of this server is needed for it." /></label>
        <div class="row wrap indent">
          <label class="row" style="margin:0">West <input type="number" step="any" bind:value={area.w} disabled={!admin} style="width:6.5em" /></label>
          <label class="row" style="margin:0">South <input type="number" step="any" bind:value={area.s} disabled={!admin} style="width:6.5em" /></label>
          <label class="row" style="margin:0">East <input type="number" step="any" bind:value={area.e} disabled={!admin} style="width:6.5em" /></label>
          <label class="row" style="margin:0">North <input type="number" step="any" bind:value={area.n} disabled={!admin} style="width:6.5em" /></label>
        </div>
        <label class="row wrap">Limit per source <input type="number" min={v.limits.most[0]} max={v.limits.most[1]} bind:value={most} disabled={!admin} style="width:6em" /><Hint text="When a source has more inside the area, the nearest are shown." /></label>
      </div>
      {#if !v.area.ok}<p class="small bad">{v.area.why}</p>{/if}
      {#if admin && !v.area.can_place}<p class="small soft"><span>Hazards to TAK may not read this server's position.</span> <button class="link" onclick={() => meshfu.open({ permissions: true })}>Permissions…</button></p>{/if}
      <p class="small soft">Wildfires and river gauges are fetched for a box around the area, rounded outward to half a degree, so that no service is given this server's exact position.</p>
      {#if admin}<div class="row wrap"><button class="primary" onclick={saveArea}>Save</button><span class="small soft">A change takes effect at each source's next fetch.</span></div>{/if}
    </div>

    <div class="card">
      <div class="row wrap"><h3 class="grow" style="margin:0">Sources</h3><SortPick s={sourceSort} />
        {#if operator}<button onclick={() => fetchNow()} disabled={!anyFree || v.dark || !!busy}>{busy === 'all' ? 'Fetching…' : 'Fetch now'}</button>{/if}</div>
      {#each sourceSort.sort(v.sources) as s (s.id)}
        <div class="src">
          <div class="row wrap">
            <strong class="grow">{s.name}</strong>
            <span class="small" class:bad={s.state === 'problem'} class:ok={s.state === 'ok'} class:soft={s.state !== 'problem' && s.state !== 'ok'}>{STATE[s.state] || s.state}</span>
            {#if admin}<button onclick={() => enable(s, !s.conf.on)}>{s.conf.on ? 'Disable' : 'Enable'}</button>{/if}
          </div>
          <p class="small soft about">{ABOUT[s.id]}</p>
          <div class="small facts">
            {#if s.host}<span><span>Last fetched:</span> {F.ago(s.fetched)}</span>{/if}
            <span><span>Shown:</span> {s.shown}</span>
            <span><span>Source:</span> <span translate="no">{s.credit}</span></span>
            {#if s.host}<span><span>Fetched from:</span> <code translate="no">{s.host}</code></span>{/if}
          </div>
          <!-- each problem and each note is a sentence of its own, in an element of its own (the translator takes one text at a time);
               a missing permission is always the first problem -->
          {#each s.problems as p, i (i)}<p class="small bad"><span>{p}</span>{#if i === 0 && admin && !s.allowed} <button class="link" onclick={() => meshfu.open({ permissions: true })}>Permissions…</button>{/if}</p>{/each}
          {#each s.notes as n, i (i)}<p class="small soft">{n}</p>{/each}
          {#if operator && s.next}<p class="small soft"><span>Can be fetched again at:</span> {F.clock(s.next)}</p>{/if}
          {#if edit[s.id]}
            <div class="row wrap small">
              {#if s.host}<label class="row" style="margin:0">Minutes between fetches <input type="number" min={s.least} max={v.limits.minutes_most} bind:value={edit[s.id].minutes} disabled={!admin} style="width:5em" /></label>
                <span class="soft">{`The minimum is ${s.least} minutes.`}</span>{/if}
              {#if s.id === 'quakes'}<label class="row" style="margin:0">List <select bind:value={edit[s.id].feed} disabled={!admin} style="width:auto;max-width:100%">{#each v.feeds as [id, words] (id)}<option value={id}>{words}</option>{/each}</select></label>{/if}
              {#if s.id === 'radio'}<label class="row wrap" style="margin:0">Minutes to keep an alert that has no end time <input type="number" min={v.limits.keep[0]} max={v.limits.keep[1]} bind:value={edit[s.id].keep} disabled={!admin} style="width:5em" /></label>{/if}
              {#if s.id === 'weather'}<label class="row check" style="margin:0"><input type="checkbox" bind:checked={edit[s.id].here} disabled={!admin} style="width:auto" /> Also show warnings without an outline that are in force at this server<Hint text="Most warnings for whole counties or zones come without an outline, and are otherwise not shown. With this enabled, this server's position, rounded to about 1 km, is sent to the National Weather Service to ask which are in force here. They are shown as a marker at this server." /></label>{/if}
              {#if admin}<button onclick={() => saveSource(s)}>Save</button>{/if}
              {#if operator && s.host && s.conf.on}<button onclick={() => fetchNow(s.id)} disabled={v.dark || !!busy || !!s.next}>{busy === s.id ? 'Fetching…' : 'Fetch now'}</button>{/if}
            </div>
          {/if}
        </div>
      {/each}
      <p class="small soft" style="margin-bottom:0">{`An item is removed from the maps when its source no longer lists it. When a source cannot be fetched, its last items stay for up to ${v.limits.hold_h} hours, each marked as not confirmed since the last successful fetch.`}</p>
    </div>

    <div class="card things">
      <div class="row wrap"><h3 class="grow" style="margin:0">Shown now</h3>{#if v.things.length > 1}<SortPick s={thingSort} />{/if}</div>
      {#if !v.things.length}<p class="soft">Nothing is shown now.</p>
      {:else}
        <!-- a table where there is room for one; on a narrow screen each row is a few lines, with the headings' words beside the values -->
        <div class="hscroll"><table>
          <thead><tr><SortTh s={thingSort} key="name" /><SortTh s={thingSort} key="kind" /><SortTh s={thingSort} key="km" /><SortTh s={thingSort} key="since" /><SortTh s={thingSort} key="until" /></tr></thead>
          <tbody>{#each thingSort.sort(v.things) as t (t.id)}
            <tr>
              <td class="what"><i class="sw" style={`background:${t.color}`}></i> <span translate="no">{t.name}</span>{#if t.level}<span class="soft small gap">{t.level}</span>{/if}
                {#each t.notes as n, i (i)}<div class="small bad">{n}</div>{/each}</td>
              <td><span>{t.kind}</span><span class="soft small gap">{SHAPE[t.on_map ? t.shape : '']}</span></td>
              <td class:none={t.km == null}><span class="lbl">Distance:</span> {t.km == null ? '' : F.dist(t.km * 1000)}</td>
              <td class:none={!t.since}><span class="lbl">Since:</span> {t.since ? F.clock(t.since) : ''}</td>
              <td class:none={!t.until}><span class="lbl">Until:</span> {t.until ? F.clock(t.until) : ''}</td>
            </tr>
          {/each}</tbody></table></div>
        <p class="small soft">{v.area.from === 'server' ? 'Distances are from this server.' : 'Distances are from the middle of the rectangle.'}</p>
      {/if}
      <div class="legend small">{#each v.legend as l (l.color)}<span><i class="sw" style={`background:${l.color}`}></i> <span>{l.words}</span></span>{/each}</div>
      <p class="small soft" style="margin-bottom:0">Markers are shown as neutral or unknown, never as friendly or hostile. How a marker's color is drawn depends on the TAK app.</p>
    </div>
  {/if}
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; max-width: 58em; min-width: 0; }
  .warn { border-color: var(--bad); } .ok { color: var(--ok); }
  .link { border: 0; background: none; padding: 0; margin-left: 0.4em; color: var(--accent); text-decoration: underline; cursor: pointer; }
  .card { min-width: 0; } label { margin: 0; }
  .wrap { flex-wrap: wrap; } .col { display: flex; flex-direction: column; gap: 0.4em; } .indent { margin: 0 0 0 1.6em; }
  .src { border-top: 1px solid var(--line); padding: 0.6em 0; display: flex; flex-direction: column; gap: 0.3em; min-width: 0; }
  .src p, .about { margin: 0; } .facts { display: flex; flex-wrap: wrap; gap: 0.2em 1.2em; color: var(--soft); } .facts code { overflow-wrap: anywhere; }
  .hscroll { overflow-x: auto; max-width: 100%; } table { border-collapse: collapse; width: 100%; font-size: 0.92em; }
  td, table :global(th) { padding: 0.25em 0.6em 0.25em 0; text-align: left; vertical-align: top; white-space: nowrap; border-top: 1px solid var(--line); }
  td.what { white-space: normal; min-width: 9em; overflow-wrap: anywhere; } .gap { margin-left: 0.5em; } .lbl { display: none; color: var(--soft); }
  .things { container-type: inline-size; }
  @container (max-width: 34em) {
    .things :global(thead) { display: none; }
    tr { display: block; padding: 0.35em 0; border-top: 1px solid var(--line); }
    td { display: inline; padding: 0 0.9em 0 0; border: 0; white-space: normal; } td.what { display: block; font-weight: 600; } td.none { display: none; }
    .lbl { display: inline; }
  }
  .sw { display: inline-block; width: 0.8em; height: 0.8em; border-radius: 2px; border: 1px solid var(--line); vertical-align: baseline; }
  .legend { display: flex; flex-wrap: wrap; gap: 0.2em 1em; margin-top: 0.6em; color: var(--soft); }
  input, select { max-width: 100%; }
</style>
