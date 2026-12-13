<script lang="ts">
  // The Coverage to TAK plugin's pane: the Coverage estimate plugin's signal estimates with what can be made of each
  // (a preview, an overlay shared with the TAK devices, a download), what is shared now with a way to take each back,
  // the selected nodes' outlines on the TAK maps, and the settings.
  // (a plugin: it reaches MeshFu only through `meshfu`, the page interface, version 2)
  import { onMount } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import Hint from '../../lib/Hint.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const say = (t: string) => meshfu.say(t)
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  // how long ago and when, in MeshFu's own words; in a locked frame (high-security mode) the page has no such helpers, so plain ones
  const agoPlain = (t: number) => { const s = Date.now() / 1000 - t; return s < 60 ? 'just now' : s < 3600 ? `${Math.floor(s / 60)} min ago` : s < 172800 ? `${Math.floor(s / 3600)} h ago` : `${Math.floor(s / 86400)} d ago` }
  const ago = (t: number) => (meshfu.format?.ago ? meshfu.format.ago(t) : agoPlain(t))
  const clock = (t: number) => (meshfu.format?.clock ? meshfu.format.clock(t) : new Date(t * 1000).toLocaleString())
  const role = $derived(meshfu.me().role), admin = $derived(role === 'admin'), operator = $derived(admin || role === 'operator')

  let v = $state<any>(null), f = $state<any>(null), busy = $state(false)
  let shown = $state<any>(null), add = $state('')
  // the view from the server; with form, the settings form starts again from what is saved
  function take(view: any, form = false) {
    v = view
    if (form || !f) f = { files: view.conf.files, outlines: view.conf.outlines, refresh_min: view.conf.refresh_min }
    if (shown && !view.results.some((r: any) => r.id === shown.id && r.t === shown.t)) shown = null      // the estimate previewed is gone or was replaced
  }
  async function load(form = false) { const out = await attempt(() => api('/api/tak-coverage')); if (out) take(out, form) }
  onMount(() => {
    load(true)
    const timer = setInterval(() => { if (document.visibilityState === 'visible' && !busy) load() }, 30000)
    const off = meshfu.on?.('granted', () => load())
    return () => { clearInterval(timer); off?.() }
  })
  async function act(fn: () => Promise<any>, done: string, form = false) {
    busy = true
    const out = await attempt(fn)
    busy = false
    if (out) { take(out, form); say(done) }
    return out
  }
  const save = () => act(() => api('/api/tak-coverage', 'PUT', { files: !!f.files, outlines: !!f.outlines, refresh_min: +f.refresh_min }), 'Saved.', true)
  const share = (r: any) => act(() => api('/api/tak-coverage/share', 'POST', { id: r.id }), 'Shared with the TAK devices.')
  const unshare = (s: any) => act(() => api('/api/tak-coverage/shared/' + s.hash, 'DELETE'), 'No longer shared.')
  const refresh = () => act(() => api('/api/tak-coverage/refresh', 'POST', {}), 'Outlines refreshed.')
  const addNode = async () => { if (add && (await act(() => api('/api/tak-coverage', 'PUT', { nodes: [...v.conf.nodes, add] }), 'Node added.'))) add = '' }
  const removeNode = (o: any) => act(() => api('/api/tak-coverage', 'PUT', { nodes: v.conf.nodes.filter((k: string) => k !== o.id) }), 'Node removed.')
  async function preview(r: any) {
    if (shown?.id === r.id) { shown = null; return }
    busy = true
    const out = await attempt(() => api('/api/tak-coverage/preview?id=' + encodeURIComponent(r.id)))
    busy = false
    if (out) shown = { ...out, id: r.id, t: r.t, title: r.title }
  }
  const file = (r: any, kind: string) => `/api/tak-coverage/download?kind=${kind}&id=${encodeURIComponent(r.id)}`

  const EVERY: [number, string][] = [[1, 'Every minute'], [2, 'Every 2 minutes'], [5, 'Every 5 minutes'], [10, 'Every 10 minutes'], [15, 'Every 15 minutes'], [30, 'Every 30 minutes'], [60, 'Every hour']]
  const size = (n: number) => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`)
  const counted = (n: number, one: string, many: string) => (n === 1 ? one : many.replace('{n}', String(n)))

  // the estimates: sorted by every column the list shows, either way
  const CAN: Record<string, string> = { ready: 'Yes', not_allowed: 'No: exact position not allowed', gone: 'No: a node is no longer listed' }
  const SHARED: Record<string, string> = { '': 'No', current: 'Yes', earlier: 'An earlier estimate' }
  const REACH = (r: any) => (r.whole === true ? 'Whole reach of the node' : r.whole === false ? "Part of the node's reach" : 'The map view it was made for')
  const sortResults = sorter<any>('tak-coverage-results', {
    title: { label: 'Coverage of', get: (r: any) => r.title },
    nodes: { label: 'Nodes', get: (r: any) => r.nodes, kind: 'number' as const },
    area: { label: 'Area', get: (r: any) => r.km[0] * r.km[1], kind: 'number' as const },
    reach: { label: 'Shows', get: REACH },
    t: { label: 'Computed', get: (r: any) => r.t, kind: 'time' as const },
    state: { label: 'Overlay possible', get: (r: any) => CAN[r.state] || r.state },
    shared: { label: 'Shared', get: (r: any) => SHARED[r.shared] || r.shared },
  }, 't')
  const results = $derived(sortResults.sort(v?.results || []))
  // what is shared now
  const sortShared = sorter<any>('tak-coverage-shared', {
    name: { label: 'File', get: (s: any) => s.name },
    title: { label: 'Coverage of', get: (s: any) => s.title },
    size: { label: 'Size', get: (s: any) => s.size, kind: 'number' as const },
    t: { label: 'Shared', get: (s: any) => s.t, kind: 'time' as const },
    who: { label: 'By', get: (s: any) => s.who },
    result_t: { label: 'Estimate computed', get: (s: any) => s.result_t, kind: 'time' as const },
  }, 't')
  const sharedRows = $derived(sortShared.sort(v?.shared || []))
  // the outlines
  const OUTLINE: Record<string, string> = { shown: 'On TAK maps', pending: 'At the next refresh', off: 'No: outlines are disabled', dark: 'No: MeshFu is dark', no_coverage: 'No: Coverage estimate is disabled',
    no_estimate: 'No: no estimate of this node alone yet', partial: "No: no estimate shows this node's whole reach", moved: 'No: the node has moved since its estimate',
    not_allowed: 'No: exact position not allowed', nothing: 'No: its estimate shows no coverage', failed: 'No: it could not be shown' }
  const sortOutlines = sorter<any>('tak-coverage-outlines', {
    name: { label: 'Node', get: (o: any) => o.name },
    radio: { label: 'Radio', get: (o: any) => o.radio },
    state: { label: 'Outline', get: (o: any) => OUTLINE[o.state] || o.state },
    t: { label: 'Estimate computed', get: (o: any) => o.t, kind: 'time' as const },
  }, 'name')
  const outlines = $derived(sortOutlines.sort(v?.outlines || []))
  const points = (ring: number[][]) => ring.map((p) => p.join(',')).join(' ')
</script>

<div class="page">
  <h2>Coverage to TAK</h2>
  <p class="small soft">Puts the Coverage estimate plugin's picture of where the mesh should be heard on the maps of the TAK devices connected to this server: as an overlay file with areas by signal level and a legend, and as an option each selected node's outline. Nothing is made or shared until an administrator enables it and an operator asks.</p>
  {#if !v || !f}<p class="soft">Loading…</p>
  {:else}
    {#if !v.coverage}<p class="note">The Coverage estimate plugin is disabled or not installed, so there are no estimates to use. An administrator enables it in the Plugin manager.</p>{/if}
    {#if !v.positions}<p class="note"><span>This plugin is not allowed to read exact node positions, so no overlay or outline can be made. A coverage picture shows where its nodes stand.</span>{#if admin && meshfu.open} <button class="link" onclick={() => meshfu.open({ permissions: true })}>Permissions…</button>{/if}</p>{/if}
    {#if v.dark}<p class="note">MeshFu is dark: nothing is shared with TAK devices and no outline is shown.</p>{/if}
    {#each v.notes || [] as n (n)}<p class="note small">{n}</p>{/each}

    <div class="card">
      <h3>Coverage estimates</h3>
      {#if !v.conf.files}<p class="small soft">{admin ? 'Overlay files are disabled. Enable them in the settings below to list the estimates here.' : 'Overlay files are disabled. An administrator enables them in the settings.'}</p>
      {:else}
        <p class="small soft">These are the signal estimates the Coverage estimate plugin last worked out for the map: the newest of all nodes in view, and of each node on its own. To add one, open the map and show the layer “Estimated coverage (signal)”, or open a node and press Coverage. For a node on its own, zoom out until its whole reach is in view. Estimates are kept until MeshFu restarts.</p>
        {#if operator}<p class="note small">A coverage overlay shows where its nodes stand. A shared overlay is offered to every TAK device connected to this server.</p>{/if}
        <div class="narrow"><SortPick s={sortResults} /></div>
        <div class="scroll"><table class="small">
          <thead><tr><SortTh s={sortResults} key="title" /><SortTh s={sortResults} key="nodes" /><SortTh s={sortResults} key="area" /><SortTh s={sortResults} key="reach" /><SortTh s={sortResults} key="t" /><SortTh s={sortResults} key="state" /><SortTh s={sortResults} key="shared" /></tr></thead>
          <tbody>{#each results as r (r.id)}
            <tr class:picked={shown?.id === r.id} class:led={operator && r.state === 'ready'}>
              <td class="wide"><b translate="no" title={r.names.join(', ')}>{r.title}</b></td>
              <td><span class="lab">Nodes</span><span>{r.nodes}</span></td>
              <td><span class="lab">Area</span><span translate="no">{`${r.km[0]} × ${r.km[1]} km`}</span></td>
              <td><span class="lab">Shows</span><span>{REACH(r)}</span></td>
              <td><span class="lab">Computed</span><span class="soft" title={clock(r.t)}>{ago(r.t)}</span></td>
              <td><span class="lab">Overlay possible</span><span class:yes={r.state === 'ready'}>{CAN[r.state] || r.state}</span></td>
              <td><span class="lab">Shared</span><span class:yes={r.shared === 'current'}>{SHARED[r.shared] || r.shared}</span></td>
            </tr>
            {#if operator && r.state === 'ready'}<tr class="actrow" class:picked={shown?.id === r.id}><td colspan="7" class="acts">
              <button onclick={() => preview(r)} disabled={busy} aria-expanded={shown?.id === r.id}>{shown?.id === r.id ? 'Hide preview' : 'Preview'}</button>
              <button class="primary" onclick={() => share(r)} disabled={busy || v.dark}>Share with TAK devices</button>
              <a class="button" href={file(r, 'package')} download>Download data package</a>
              <a class="button" href={file(r, 'kmz')} download>Download KMZ</a>
            </td></tr>{/if}
          {:else}<tr><td colspan="7" class="soft">{v.coverage ? 'The Coverage estimate plugin has no signal estimate yet. Show its layer on the map to make one.' : 'No estimates: the Coverage estimate plugin is not enabled.'}</td></tr>{/each}</tbody>
        </table></div>
        {#if shown}
          <h4>{`Preview: ${shown.name}`}</h4>
          <div class="prev">
            <svg viewBox={`0 0 ${shown.width} ${shown.height}`} role="img" aria-label="The overlay's areas, north up" preserveAspectRatio="xMidYMid meet">
              <rect x="0" y="0" width={shown.width} height={shown.height} class="frame" />
              {#each shown.areas as [lv, ring], i (i)}<polygon points={points(ring)} fill={shown.levels[lv - 1].color} fill-opacity="0.6" />{/each}
            </svg>
            <ul class="keys">{#each shown.levels as lv (lv.name)}<li><span class="swatch" style={`background:${lv.color}`}></span> <span>{lv.name}</span></li>{/each}</ul>
          </div>
          <p class="small soft">{counted(shown.areas_count, 'This is what a TAK app is given: 1 area, north up, inside the frame of the estimate.', 'This is what a TAK app is given: {n} areas, north up, inside the frame of the estimate.')} <span>{`The data package is ${size(shown.package_bytes)}.`}</span></p>
          <p class="small soft">The legend below goes with the overlay, in English, as written here.</p>
          <pre class="legend" translate="no">{shown.lines.join('\n')}</pre>
        {/if}
        <p class="small soft">The overlay is a KMZ file packed as a TAK data package. TAK apps list a shared one among this server's data packages, where each person downloads it to see it on their map. The KMZ alone can be imported into a TAK app by hand.</p>
      {/if}
    </div>

    <div class="card">
      <h3>Shared with TAK devices</h3>
      {#if !v.shared.length}<p class="small soft">No overlay is shared.</p>
      {:else}
        <div class="narrow"><SortPick s={sortShared} /></div>
        <div class="scroll"><table class="small">
          <thead><tr><SortTh s={sortShared} key="name" /><SortTh s={sortShared} key="title" /><SortTh s={sortShared} key="size" /><SortTh s={sortShared} key="t" /><SortTh s={sortShared} key="who" /><SortTh s={sortShared} key="result_t" />{#if operator}<th></th>{/if}</tr></thead>
          <tbody>{#each sharedRows as s (s.hash)}
            <tr>
              <td class="wide"><b translate="no">{s.name}</b></td>
              <td><span class="lab">Coverage of</span><span translate="no">{s.title}</span></td>
              <td><span class="lab">Size</span><span translate="no">{size(s.size)}</span></td>
              <td><span class="lab">Shared</span><span class="soft" title={clock(s.t)}>{ago(s.t)}</span></td>
              <td class:none={!s.who}><span class="lab">By</span><span translate="no">{s.who}</span></td>
              <td><span class="lab">Estimate computed</span><span class="soft" title={clock(s.result_t)}>{ago(s.result_t)}</span></td>
              {#if operator}<td class="acts"><button onclick={() => unshare(s)} disabled={busy}>Stop sharing</button></td>{/if}
            </tr>
          {/each}</tbody>
        </table></div>
        <p class="small soft">“Stop sharing” removes the file from the server's list. A device that already downloaded it keeps its copy.</p>
      {/if}
      <p class="small soft">{`At most ${v.limits.shared} overlays are shared at once. A newer overlay of the same node replaces the earlier one.`}</p>
    </div>

    <div class="card">
      <div class="row wrap">
        <h3 class="grow" style="margin:0">Outlines on TAK maps</h3>
        {#if operator && v.conf.outlines}<button onclick={refresh} disabled={busy}>Refresh now</button>{/if}
      </div>
      <p class="small soft">The edge of a selected node's covered area, drawn on the TAK devices' maps as a shape, with nothing to download. It is made from an estimate of that node alone with its whole reach in view, and is one line around its largest covered area: places inside the line may still have no coverage.</p>
      {#if !v.conf.outlines}<p class="small soft">{admin ? 'Outlines are disabled. Enable them in the settings below.' : 'Outlines are disabled. An administrator enables them in the settings.'}</p>{/if}
      {#if v.conf.nodes.length}
        <div class="narrow"><SortPick s={sortOutlines} /></div>
        <div class="scroll"><table class="small">
          <thead><tr><SortTh s={sortOutlines} key="name" /><SortTh s={sortOutlines} key="radio" /><SortTh s={sortOutlines} key="state" /><SortTh s={sortOutlines} key="t" />{#if admin}<th></th>{/if}</tr></thead>
          <tbody>{#each outlines as o (o.id)}
            <tr>
              <td class="wide"><b translate="no">{o.name}</b></td>
              <td><span class="lab">Radio</span><span translate="no">{o.radio}</span></td>
              <td class="wide"><span class="lab">Outline</span><span class:yes={o.state === 'shown'}>{OUTLINE[o.state] || o.state}</span>{#if o.cut} <span class="soft">The line runs along the limit of the estimate.</span>{/if}</td>
              <td class:none={!o.t}><span class="lab">Estimate computed</span><span class="soft" title={o.t ? clock(o.t) : ''}>{o.t ? ago(o.t) : ''}</span></td>
              {#if admin}<td class="acts"><button onclick={() => removeNode(o)} disabled={busy}>Remove</button></td>{/if}
            </tr>
          {/each}</tbody>
        </table></div>
      {:else}<p class="small soft">No node is selected.</p>{/if}
      {#if admin}
        <div class="row wrap" style="margin-top:0.6em">
          <select bind:value={add} aria-label="Node to add" style="width:auto; max-width:100%">
            <option value="">Select a node…</option>
            {#each v.choices as c (c.id)}<option value={c.id}>{`${c.name} (${c.radio})`}</option>{/each}
          </select>
          <button onclick={addNode} disabled={busy || !add || v.conf.nodes.length >= v.limits.outlines}>Add node</button>
        </div>
        <p class="small soft">{`Only nodes whose exact position this plugin may read are listed. At most ${v.limits.outlines} nodes. An outline is removed when its node is removed from MeshFu or has moved since its estimate.`}</p>
      {/if}
    </div>

    <div class="card">
      <h3>Settings</h3>
      {#if !admin}<p class="small soft">Only administrators change these settings.</p>
      {:else}
        <label class="tick"><input type="checkbox" bind:checked={f.files} /> <span>Enable overlay files</span><Hint text="Operators can then preview the overlay of a coverage estimate, share it with the TAK devices and download it." /></label>
        <label class="tick"><input type="checkbox" bind:checked={f.outlines} /> <span>Enable outlines on TAK maps</span><Hint text="The outlines of the nodes selected above are then drawn on the map of every TAK device connected to this server." /></label>
        <div class="grid">
          <label>Refresh outlines<Hint text="How often every outline is sent again. An outline that is not refreshed disappears from the TAK maps a little later." />
            <select bind:value={f.refresh_min}>{#each EVERY as [n, text] (n)}<option value={n}>{text}</option>{/each}{#if !EVERY.some(([n]) => n === f.refresh_min)}<option value={f.refresh_min}>{`Every ${f.refresh_min} minutes`}</option>{/if}</select></label>
        </div>
        <div class="row wrap" style="margin-top:0.6em"><button class="primary" onclick={save} disabled={busy}>Save</button></div>
      {/if}
    </div>
  {/if}
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; min-width: 0; max-width: 76em; } .wrap { flex-wrap: wrap; }
  h4 { margin: 0.9em 0 0.4em; font-size: 1em; overflow-wrap: anywhere; }
  .note { margin: 0.3em 0; padding: 0.4em 0.6em; border-left: 3px solid var(--accent); background: var(--bg); color: var(--ink); }
  .tick { display: flex; flex-wrap: wrap; gap: 0.35em; align-items: center; margin: 0.3em 0; color: var(--ink); } .tick input { width: auto; margin: 0; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 14em), 1fr)); gap: 0.6em 1em; margin-top: 0.6em; }
  .grid label { display: flex; flex-wrap: wrap; align-items: center; margin: 0; min-width: 0; } .grid select { width: 100%; min-width: 0; margin-top: 0.2em; }
  select { max-width: 100%; }
  .scroll { overflow-x: auto; margin-top: 0.5em; }
  table { width: 100%; border-collapse: collapse; white-space: nowrap; } td.wide { white-space: normal; min-width: 9em; overflow-wrap: anywhere; }
  .lab, .narrow { display: none; }
  table :global(th) { text-align: left; background: var(--panel); color: var(--soft); }
  table :global(th), td { padding: 0.3em 0.8em 0.3em 0; border-bottom: 1px solid var(--line); vertical-align: top; }
  table :global(th[aria-sort="ascending"]), table :global(th[aria-sort="descending"]) { color: var(--accent); }
  tr.picked td { background: var(--bg); }
  .yes { color: var(--ok); }
  .acts { white-space: normal; } .acts button, .acts .button { margin: 0 0.3em 0.3em 0; }
  tr.led td { border-bottom: 0; } tr.actrow td { padding-top: 0.1em; }
  .button { display: inline-block; padding: 0.35em 0.7em; border: 1px solid var(--line); border-radius: 6px; background: var(--panel); color: var(--ink); text-decoration: none; font: inherit; }
  .link { border: 0; background: none; padding: 0; color: var(--accent); text-align: left; cursor: pointer; }
  .prev { display: flex; flex-wrap: wrap; gap: 0.8em 1.2em; align-items: flex-start; }
  .prev svg { width: min(100%, 26em); height: auto; border: 1px solid var(--line); border-radius: 6px; background: var(--bg); }
  .frame { fill: none; stroke: var(--soft); stroke-width: 0.5; }
  .keys { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 0.25em; color: var(--ink); }
  .swatch { display: inline-block; width: 1em; height: 1em; border-radius: 3px; vertical-align: middle; border: 1px solid var(--line); opacity: 0.8; }
  .legend { margin: 0 0 0.5em; padding: 0.5em 0.7em; border: 1px solid var(--line); border-radius: 6px; background: var(--bg); color: var(--ink); font: inherit; font-size: 0.92em; white-space: pre-wrap; overflow-wrap: anywhere; }
  @media (max-width: 760px) {
    .narrow { display: block; margin-top: 0.5em; } .scroll { overflow: visible; }
    table, tbody, tr, td { display: block; white-space: normal; } thead { display: none; }
    tr { padding: 0.45em 0; border-bottom: 1px solid var(--line); } td, td.wide { border: 0; padding: 0.1em 0.3em; min-width: 0; overflow-wrap: anywhere; } td.none { display: none; }
    .lab { display: inline; color: var(--soft); margin-right: 0.5em; }
    .acts { padding-top: 0.35em; } tr.led { border-bottom: 0; padding-bottom: 0; } tr.actrow { padding-top: 0; }
  }
</style>
