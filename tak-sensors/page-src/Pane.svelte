<script lang="ts">
  // The Sensors to TAK plugin's pane: which readings MeshFu shows as sensor markers on the TAK devices' maps, the
  // sensors with what became of each, and one marker's remarks as a TAK user reads them.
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
  // how long ago, in MeshFu's own words; in a locked frame (high-security mode) the page has no such helper, so plain ones
  const agoPlain = (t: number) => { const s = Date.now() / 1000 - t; return s < 60 ? 'just now' : s < 3600 ? `${Math.floor(s / 60)} min ago` : s < 172800 ? `${Math.floor(s / 3600)} h ago` : `${Math.floor(s / 86400)} d ago` }
  const ago = (t: number) => (meshfu.format?.ago ? meshfu.format.ago(t) : agoPlain(t))
  const role = $derived(meshfu.me().role), admin = $derived(role === 'admin'), operator = $derived(admin || role === 'operator')

  let v = $state<any>(null), f = $state<any>(null), busy = $state(false)
  let picked = $state(''), find = $state(''), moreKinds = $state(false), lat = $state(''), lon = $state(''), unitsFromMe = $state(false)
  // the view from the server; with form, the settings form starts again from what is saved
  function take(view: any, form = false) {
    v = view
    if (form || !f) {
      f = { ...view.conf, radios: [...view.conf.radios], readings: [...view.conf.readings] }
      // units not chosen yet: the form starts from the units this person uses in MeshFu; the server uses metric until saved
      unitsFromMe = !f.units
      if (!f.units) f.units = meshfu.prefs?.()?.units === 'imperial' ? 'imperial' : 'metric'
    }
  }
  async function load(form = false) { const out = await attempt(() => api('/api/tak-sensors')); if (out) take(out, form) }
  onMount(() => {
    load(true)
    const timer = setInterval(() => { if (document.visibilityState === 'visible') load() }, 60000)
    const off = meshfu.on?.('granted', () => load())
    return () => { clearInterval(timer); off?.() }
  })
  // a change of settings; with form, the settings form starts again from what is now saved (selecting a node or
  // setting a position leaves what is being edited in the form alone)
  async function change(body: object, done = 'Saved.', form = true) {
    busy = true
    const out = await attempt(() => api('/api/tak-sensors', 'PUT', body))
    busy = false
    if (out) { take(out, form); say(done) }
    return !!out
  }
  const save = () => change({ on: !!f.on, radios: f.radios, which: f.which, readings: f.readings, max_age_min: +f.max_age_min, units: f.units, low_battery: Math.round(+f.low_battery), refresh_min: +f.refresh_min, most: Math.round(+f.most) })
  async function refresh() { busy = true; const out = await attempt(() => api('/api/tak-sensors/refresh', 'POST', {})); busy = false; if (out) { take(out); say('Markers refreshed.') } }
  const tick = (list: string[], key: string) => (list.includes(key) ? list.filter((x) => x !== key) : [...list, key])
  const select = (r: any) => change({ nodes: tick(v.conf.nodes, r.id) }, r.selected ? 'Removed from the selected nodes.' : 'Added to the selected nodes.', false)

  // settings: what there is to choose from
  const AGES: [number, string][] = [[30, '30 minutes'], [60, '1 hour'], [120, '2 hours'], [360, '6 hours'], [720, '12 hours'], [1440, '24 hours'], [4320, '3 days'], [10080, '7 days']]
  const EVERY: [number, string][] = [[1, 'Every minute'], [2, 'Every 2 minutes'], [5, 'Every 5 minutes'], [10, 'Every 10 minutes'], [15, 'Every 15 minutes'], [30, 'Every 30 minutes'], [60, 'Every hour']]
  const FIRST = ['battery', 'voltage', 'temperature', 'relative_humidity', 'barometric_pressure']
  const mainKinds = $derived((v?.kinds || []).filter((k: any) => k.nodes > 0 || FIRST.includes(k.key) || v.conf.readings.includes(k.key)))
  const otherKinds = $derived((v?.kinds || []).filter((k: any) => !mainKinds.includes(k)))

  // the list: sorts by every column it shows, either way
  const POSITION: Record<string, string> = { exact: 'Known', approximate: 'Approximate', hand: 'Set by hand' }
  const STATE: Record<string, string> = { shown: 'Yes', pending: 'At the next refresh', off: 'No: markers are disabled', dark: 'No: MeshFu is dark', no_position: 'No: position not known',
    over: 'No: over the marker limit', not_chosen: 'No: not selected', old: 'No: no recent readings' }
  const where = (r: any) => POSITION[r.position] || 'Not known'
  const readingsText = (r: any) => r.readings.map((x: any) => `${x.label} ${x.text}`).join(', ')
  const batteryRank = (r: any) => r.battery ?? (r.battery_text === 'low' ? 0 : r.battery_text ? 101 : null)
  // the server's words for a battery, as the list says them (a wireless sensor that reports its battery as good: "Normal")
  const BATTERY: Record<string, string> = { low: 'Low', OK: 'Normal', 'external power': 'External power' }
  const batteryText = (r: any) => BATTERY[r.battery_text] || r.battery_text
  const COLS = {
    name: { label: 'Name', get: (r: any) => r.name },
    radio: { label: 'Radio', get: (r: any) => r.radio },
    readings: { label: 'Readings', get: (r: any) => readingsText(r) },
    t: { label: 'Age', get: (r: any) => r.t || null, kind: 'time' as const },
    battery: { label: 'Battery', get: batteryRank, kind: 'number' as const },
    position: { label: 'Position', get: where },
    state: { label: 'On TAK maps', get: (r: any) => STATE[r.state] || r.state },
  }
  // with a selected list the table has one more column, so that list has a sorter of its own
  const sortAll = sorter<any>('tak-sensors', COLS, 'name')
  const sortListed = sorter<any>('tak-sensors-selected', { selected: { label: 'Selected', get: (r: any) => r.selected, kind: 'flag' as const }, ...COLS }, 'name')
  const listed = $derived(v?.conf.which === 'list')
  const list = $derived(listed ? sortListed : sortAll)
  const rows = $derived(list.sort((v?.rows || []).filter((r: any) => !find || (r.name + ' ' + r.node_id + ' ' + r.radio).toLowerCase().includes(find.toLowerCase()))))
  const counted = (n: number, one: string, many: string) => (n === 1 ? one : many.replace('{n}', String(n)))

  // the preview: the sensor picked in the list, else the first one on the TAK maps
  const one = $derived((v?.rows || []).find((r: any) => r.id === picked) || (v?.rows || []).find((r: any) => r.state === 'shown') || (v?.rows || []).find((r: any) => r.remarks) || null)
  const placed = $derived(one && v?.conf.places ? v.conf.places[one.id] : null)
  // the position boxes follow the sensor picked and what is saved for it, and are left alone while the list only reloads
  const placedKey = $derived(one ? `${one.id}|${placed ? placed.lat + ',' + placed.lon : ''}` : '')
  $effect(() => { const [la, lo] = (placedKey.split('|').pop() || '').split(','); lat = la || ''; lon = lo || '' })
  async function setPlace() {
    const la = parseFloat(lat), lo = parseFloat(lon)
    if (!isFinite(la) || !isFinite(lo) || Math.abs(la) > 90 || Math.abs(lo) > 180) { say('Enter a latitude from -90 to 90 and a longitude from -180 to 180.'); return }
    await change({ places: { [one.id]: { lat: la, lon: lo } } }, 'Position saved.', false)
  }
  const removePlace = () => change({ places: { [one.id]: null } }, 'Position removed.', false)
</script>

<div class="page">
  <h2>Sensors to TAK</h2>
  <p class="small soft">Shows the readings MeshFu collects from mesh nodes and wireless sensors (battery, temperature, humidity and more) as sensor markers on the maps of the TAK devices connected to this server. Nothing is shown until an administrator enables it and chooses the radios.</p>
  {#if !v || !f}<p class="soft">Loading…</p>
  {:else}
    {#if v.dark}<p class="note">MeshFu is dark: no markers are shown.</p>{/if}
    {#if !v.positions.allowed}<p class="note"><span>This plugin is not allowed to read node positions, so only sensors placed by hand are shown.</span>{#if admin && meshfu.open} <button class="link" onclick={() => meshfu.open({ permissions: true })}>Permissions…</button>{/if}</p>
    {:else if v.positions.how === 'approximate'}<p class="note">{`Positions are approximate: this plugin is given node positions only to within about ${v.positions.within}, and the markers say so.`}</p>{/if}

    <div class="card">
      <h3>Settings</h3>
      {#if !admin}<p class="small soft">{v.conf.on ? 'Sensor markers are enabled. Only administrators change these settings.' : 'Sensor markers are disabled. Only administrators change these settings.'}</p>
      {:else}
        <label class="tick"><input type="checkbox" bind:checked={f.on} /> <span>Enable sensor markers on TAK devices</span></label>
        <h4>Radios</h4>
        <div class="pick" role="group" aria-label="Radios">
          {#each v.radios as r (r.id)}
            <label class="tick"><input type="checkbox" checked={f.radios.includes(r.id)} onchange={() => (f.radios = tick(f.radios, r.id))} /> <span translate="no">{r.label}</span></label>
          {:else}<span class="small soft">No radio has been heard from yet.</span>{/each}
        </div>
        <p class="small soft">Only nodes of the selected radios are shown. With no radio selected, nothing is shown.</p>
        <h4>Nodes</h4>
        <select bind:value={f.which} aria-label="Nodes" style="width:auto">
          <option value="all">All nodes with a position and readings</option>
          <option value="list">Only the nodes selected below</option>
        </select>
        <h4>Readings to include</h4>
        <div class="pick" role="group" aria-label="Readings to include">
          {#each mainKinds as k (k.key)}
            <label class="tick"><input type="checkbox" checked={f.readings.includes(k.key)} onchange={() => (f.readings = tick(f.readings, k.key))} /> <span>{k.label}</span>{#if k.unit} <span class="soft" translate="no">({k.unit})</span>{/if}</label>
          {/each}
          {#if otherKinds.length}<button class="mini" onclick={() => (moreKinds = !moreKinds)} aria-expanded={moreKinds}>{moreKinds ? 'Fewer readings' : 'More readings'}</button>{/if}
        </div>
        {#if moreKinds}
          <div class="pick" role="group" aria-label="More readings">
            {#each otherKinds as k (k.key)}
              <label class="tick"><input type="checkbox" checked={f.readings.includes(k.key)} onchange={() => (f.readings = tick(f.readings, k.key))} /> <span>{k.label}</span>{#if k.unit} <span class="soft" translate="no">({k.unit})</span>{/if}</label>
            {/each}
          </div>
        {/if}
        <p class="small soft">A node is shown as a sensor when it has at least one of these readings. Each marker lists them with their units and how long ago they were read.</p>
        <p class="small soft">Selecting battery or voltage shows almost every node, because nearly all mesh nodes report them.</p>
        <div class="grid">
          <label>Oldest reading to show<Hint text="A reading older than this is left out. A marker is removed when none of its node's readings is recent enough." />
            <select bind:value={f.max_age_min}>{#each AGES as [n, text] (n)}<option value={n}>{text}</option>{/each}{#if !AGES.some(([n]) => n === f.max_age_min)}<option value={f.max_age_min}>{`${f.max_age_min} minutes`}</option>{/if}</select></label>
          <label>Units<Hint text="The units the markers use: metric (°C, hPa, m/s, mm) or US (°F, inHg, mph, in)." />
            <select bind:value={f.units}><option value="metric">Metric units</option><option value="imperial">US units</option></select></label>
          <label>Low battery level (%)<Hint text="Below this level a marker says “low battery” first. Enter 0 to never say it." />
            <input type="number" min="0" max="100" step="1" bind:value={f.low_battery} /></label>
          <label>Refresh markers<Hint text="How often every marker is sent again with the newest readings. A marker that is not refreshed disappears from the TAK maps a little later." />
            <select bind:value={f.refresh_min}>{#each EVERY as [n, text] (n)}<option value={n}>{text}</option>{/each}{#if !EVERY.some(([n]) => n === f.refresh_min)}<option value={f.refresh_min}>{`Every ${f.refresh_min} minutes`}</option>{/if}</select></label>
          <label>Marker limit<Hint text="With more sensors than this, the ones read most recently are shown. From 1 to 1000." />
            <input type="number" min="1" max="1000" step="1" bind:value={f.most} /></label>
        </div>
        {#if unitsFromMe}<p class="small soft">Units have not been chosen yet. Markers use metric units until you save; the units selected here are the ones you use in MeshFu.</p>{/if}
        <div class="row wrap" style="margin-top:0.6em"><button class="primary" onclick={save} disabled={busy}>Save</button></div>
      {/if}
    </div>

    <div class="card">
      <div class="row wrap">
        <h3 class="grow" style="margin:0">Sensors</h3>
        <input bind:value={find} placeholder="Find a sensor" aria-label="Find a sensor" style="width:11em" />
        {#if operator}<button onclick={refresh} disabled={busy}>Refresh now</button>{/if}
      </div>
      <p class="small soft">{#if !v.conf.on}<span>Sensor markers are disabled: nothing is on the TAK maps.</span>
        {:else if !v.conf.radios.length}<span>No radio is selected: nothing is on the TAK maps.</span>
        {:else}<span>{counted(v.counts.shown, '1 sensor is on the TAK maps.', '{n} sensors are on the TAK maps.')}</span> <span>{v.at ? `Last refreshed ${ago(v.at)}.` : 'Not refreshed yet.'}</span>{/if}</p>
      {#if v.counts.no_position}<p class="note small">{counted(v.counts.no_position, '1 sensor has no known position and is not shown.', '{n} sensors have no known position and are not shown.')}</p>{/if}
      {#if v.counts.over}<p class="note small">{counted(v.counts.over, '1 sensor is over the marker limit and is not shown.', '{n} sensors are over the marker limit and are not shown.')}</p>{/if}
      {#if v.note}<p class="note small" translate="no">{v.note}</p>{/if}
      <div class="narrow"><SortPick s={list} /></div>
      <!-- a table on a wide screen; on a narrow one each sensor is a block of its own, with every column named -->
      <div class="scroll"><table class="small">
        <thead><tr>{#if listed}<SortTh s={list} key="selected" />{/if}<SortTh s={list} key="name" /><SortTh s={list} key="radio" /><SortTh s={list} key="readings" /><SortTh s={list} key="t" /><SortTh s={list} key="battery" /><SortTh s={list} key="position" /><SortTh s={list} key="state" /></tr></thead>
        <tbody>{#each rows as r (r.id)}
          <tr class:picked={one?.id === r.id}>
            {#if listed}<td><label class="tick"><input type="checkbox" checked={r.selected} disabled={!admin || busy} onchange={() => select(r)} aria-label="Show this node" /> <span class="lab">Selected</span></label></td>{/if}
            <td><button class="link" translate="no" onclick={() => (picked = r.id)} title="Preview this marker">{r.name}</button></td>
            <td><span class="lab">Radio</span><span translate="no">{r.radio}</span></td>
            <td class="wide" class:none={!r.readings.length}><span class="lab">Readings</span><span translate="no">{readingsText(r)}</span></td>
            <td class:none={!r.t}><span class="lab">Age</span><span class="soft">{r.t ? ago(r.t) : ''}</span></td>
            <td class:none={!r.battery_text}><span class="lab">Battery</span><span class:low={r.low}>{batteryText(r)}</span></td>
            <td><span class="lab">Position</span><span>{where(r)}</span></td>
            <td><span class="lab">On TAK maps</span><span class:yes={r.state === 'shown'}>{STATE[r.state] || r.state}</span></td>
          </tr>
        {:else}<tr><td colspan={listed ? 8 : 7} class="soft">{!v.conf.radios.length ? 'Select a radio in the settings to list its sensors.' : find ? 'No sensor matches.' : 'No node of the selected radios has a recent reading of the selected kinds.'}</td></tr>{/each}</tbody>
      </table></div>
      {#if v.more}<p class="small soft">{counted(v.more, '1 more sensor is not listed here.', '{n} more sensors are not listed here.')}</p>{/if}
      {#if listed}<p class="small soft">{admin ? 'Select the nodes to show. A selected node appears on the TAK maps once it has a position and a recent reading.' : 'An administrator selects the nodes to show.'}</p>{/if}
    </div>

    <div class="card">
      <h3>Marker preview</h3>
      {#if !one}<p class="small soft">When a sensor is listed above, its marker is previewed here as a TAK user reads it.</p>
      {:else}
        <p class="small soft">{one.state === 'shown' ? `This is the marker on the TAK maps now, sent ${ago(one.sent)}.` : 'This sensor is not on the TAK maps now. This is what its marker would say.'}</p>
        <p class="name" translate="no">{one.marker}</p>
        {#if one.remarks}<pre class="remarks" translate="no">{one.remarks}</pre>{:else}<p class="small soft">It has no recent reading of the selected kinds, so there is nothing to say.</p>{/if}
        <p class="small soft">{`The marker is a neutral ground sensor (type ${v.type}). MeshFu's own marker for the same mesh node has the node's name alone.`}</p>
        {#if admin && (one.position === null || one.position === 'hand' || placed)}
          <h4>Position set by hand</h4>
          <p class="small soft">{one.position === null || one.position === 'hand' ? 'MeshFu has no position for this node. To show the sensor, enter where it is. Wireless sensors report no position.' : 'This node reports its own position now, which is used instead of the one set here.'}</p>
          <div class="row wrap">
            <label class="row" style="margin:0">Latitude <input bind:value={lat} inputmode="decimal" placeholder="44.5" style="width:8em" /></label>
            <label class="row" style="margin:0">Longitude <input bind:value={lon} inputmode="decimal" placeholder="-72.5" style="width:8em" /></label>
            <button onclick={setPlace} disabled={busy}>Save position</button>
            {#if placed}<button onclick={removePlace} disabled={busy}>Remove position</button>{/if}
          </div>
        {/if}
      {/if}
    </div>
  {/if}
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; min-width: 0; max-width: 70em; } .wrap { flex-wrap: wrap; }
  h4 { margin: 0.9em 0 0.3em; font-size: 1em; }
  .note { margin: 0.3em 0; padding: 0.4em 0.6em; border-left: 3px solid var(--accent); background: var(--bg); color: var(--ink); }
  .pick { display: flex; flex-wrap: wrap; gap: 0.3em 1em; align-items: center; }
  .tick { display: inline-flex; gap: 0.35em; align-items: center; margin: 0; color: var(--ink); } .tick input { width: auto; margin: 0; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 14em), 1fr)); gap: 0.6em 1em; margin-top: 0.6em; }
  .grid label { display: flex; flex-wrap: wrap; align-items: center; margin: 0; min-width: 0; } .grid select, .grid input { width: 100%; min-width: 0; margin-top: 0.2em; }
  select, input { max-width: 100%; }
  .scroll { overflow-x: auto; max-height: 60vh; overflow-y: auto; margin-top: 0.5em; }
  table { width: 100%; border-collapse: collapse; white-space: nowrap; } td.wide { white-space: normal; min-width: 14em; }
  .lab, .narrow { display: none; }
  table :global(th) { text-align: left; position: sticky; top: 0; background: var(--panel); color: var(--soft); }
  table :global(th), td { padding: 0.25em 0.8em 0.25em 0; border-bottom: 1px solid var(--line); }
  table :global(th[aria-sort="ascending"]), table :global(th[aria-sort="descending"]) { color: var(--accent); }
  tr.picked td { background: var(--bg); }
  .low { color: var(--bad); font-weight: 600; } .yes { color: var(--ok); }
  .link { border: 0; background: none; padding: 0; color: var(--accent); text-align: left; cursor: pointer; }
  .name { margin: 0.4em 0 0.2em; font-weight: 600; overflow-wrap: anywhere; }
  @media (max-width: 640px) {
    .narrow { display: block; margin-top: 0.5em; } .scroll { overflow: visible; max-height: none; }
    table, tbody, tr, td { display: block; white-space: normal; } thead { display: none; }
    tr { padding: 0.45em 0; border-bottom: 1px solid var(--line); } td, td.wide { border: 0; padding: 0.1em 0.3em; min-width: 0; overflow-wrap: anywhere; } td.none { display: none; }
    .lab { display: inline; color: var(--soft); margin-right: 0.5em; }
  }
  .remarks { margin: 0 0 0.5em; padding: 0.5em 0.7em; border: 1px solid var(--line); border-radius: 6px; background: var(--bg); color: var(--ink); font: inherit; white-space: pre-wrap; overflow-wrap: anywhere; }
</style>
