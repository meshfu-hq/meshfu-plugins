<script lang="ts">
  // The TAK record and replay plugin's pane: what is recorded and who can read it, the replay (time span, moment,
  // play), the devices recorded, the events, the files, and for administrators the settings and erasing.
  // (it reaches MeshFu only through `meshfu`, the page interface, version 2)
  import { onMount, onDestroy } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import Controls from './Controls.svelte'
  import { R, setSpan, choose, show, share, query, changed, when } from './replay.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const say = (t: string) => meshfu.say(t)
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  const role = $derived(meshfu.me().role), admin = $derived(role === 'admin'), operator = $derived(admin || role === 'operator')

  let v = $state<any>(null), devices = $state<any[]>([]), events = $state<any[]>([]), more = $state(false), kind = $state('')
  let s = $state<any>(null), xml = $state<Record<number, string>>({}), fromText = $state(''), toText = $state('')
  let timer: ReturnType<typeof setInterval>, stop: (() => void) | undefined

  const KIND: Record<string, string> = { chat: 'Chat', alert: 'Alert', cancel: 'Alert canceled', gone: 'Left the server', event: 'Other event' }
  const words = (e: any) => (e.kind === 'event' ? (e.words ? `${e.words} (${e.type})` : e.type) : e.words)
  const mb = (bytes: number) => (bytes / 1048576 < 10 ? (bytes / 1048576).toFixed(1) : String(Math.round(bytes / 1048576)))
  const devSort = sorter<any>('tak-replay-devices', {
    name: { label: 'Name', get: (d) => d.name }, team: { label: 'Team', get: (d) => d.team },
    first: { label: 'First seen', get: (d) => d.first, kind: 'time' }, last: { label: 'Last seen', get: (d) => d.last, kind: 'time' },
    points: { label: 'Points kept', get: (d) => d.points, kind: 'number' },
  }, 'last')
  const eventCols = {
    t: { label: 'Time', get: (e: any) => e.t, kind: 'time' as const }, name: { label: 'Device', get: (e: any) => e.name },
    kind: { label: 'Kind', get: (e: any) => KIND[e.kind] || e.kind }, words: { label: 'Text', get: (e: any) => words(e) },
  }
  const eventSort = sorter<any>('tak-replay-events', eventCols, 't'), nearSort = sorter<any>('tak-replay-near', eventCols, 't')

  // the two boxes of the time span hold this device's local time
  const two = (n: number) => String(n).padStart(2, '0')
  const toBox = (t: number) => { const d = new Date(t * 1000); return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}T${two(d.getHours())}:${two(d.getMinutes())}:${two(d.getSeconds())}` }
  const fromBox = (text: string) => { const t = new Date(text).getTime(); return isFinite(t) ? Math.floor(t / 1000) : null }

  async function load() {
    const out = await attempt(() => api('/api/tak-replay'))
    if (!out) return
    v = out
    if (!s) s = JSON.parse(JSON.stringify(out.conf))
    devices = (await attempt(() => api('/api/tak-replay/devices')))?.devices || devices
    if (operator && !R.to && v.span) whole()
    else if (operator && R.to && !fromText) { fromText = toBox(R.from); toText = toBox(R.to); loadEvents() }
  }
  onMount(() => {
    load()
    timer = setInterval(load, 20000)
    stop = meshfu.on?.('changed', async () => { await load(); if (operator) { changed(v); loadEvents() } })      // settings saved, or something erased
  })
  onDestroy(() => { clearInterval(timer); stop?.() })

  // ---- the time span
  function span(a: number, b: number) { setSpan(a, b); fromText = toBox(a); toText = toBox(b); loadEvents() }
  function whole() { if (v?.span) span(Math.floor(v.span.from), Math.ceil(v.span.to)) }
  function last(hours: number) { const now = Math.ceil(Date.now() / 1000); span(now - hours * 3600, now) }
  function typed() {
    const a = fromBox(fromText), b = fromBox(toText)
    if (a == null || b == null || a >= b) { say('Choose a start that is before the end.'); return }
    span(a, b)
  }
  // ---- the devices chosen (none: all of them)
  function toggle(uid: string) { choose(R.uids.includes(uid) ? R.uids.filter((u) => u !== uid) : [...R.uids, uid]); loadEvents() }
  async function loadEvents() {
    if (!operator || !(R.to > R.from)) return
    const out = await attempt(() => api('/api/tak-replay/events?' + query(kind ? { kind } : {})))
    if (out) { events = out.events; more = out.more }
  }
  async function showXml(e: any) {
    if (xml[e.id] != null) { delete xml[e.id]; return }
    const out = await attempt(() => api('/api/tak-replay/events/' + e.id))
    if (out) xml[e.id] = out.xml
  }
  function onMap(on: boolean) {
    show(on)
    if (on && !R.shown) say('Allow this plugin to draw on the map first.')
  }
  // a file: the server says first whether it can be written (a time span may hold more than one file may), then the
  // browser saves it
  async function download(kind: 'gpx' | 'kml') {
    if (!(R.to > R.from)) { say('Choose a time span first.'); return }
    if (!(await attempt(() => api('/api/tak-replay/export?' + query({ kind }))))) return
    const a = document.createElement('a'); a.href = `/api/tak-replay/export.${kind}?` + query(); a.download = ''; a.click()
  }
  function center() { if (R.center) meshfu.map.focus({ lat: R.center.lat, lon: R.center.lon, name: 'TAK replay' }) }
  async function shareIt(on: boolean) { try { await share(on) } catch (e: any) { say(e?.message || String(e)) } load() }

  // ---- administrators: the settings, and erasing
  async function save() {
    const out = await attempt(() => api('/api/tak-replay', 'PUT', { on: !!s.on, days: Number(s.days), max_mb: Number(s.max_mb), kinds: s.kinds, share: !!s.share }))
    if (out) { v = out; s = JSON.parse(JSON.stringify(out.conf)); say('Saved.'); load() }
  }
  async function erase(all: boolean) {
    if (!all && !(R.to > R.from)) { say('Choose a time span first.'); return }
    const ask = all ? 'Erase the whole record? This cannot be undone.' : `Erase everything recorded from ${when(meshfu, R.from)} to ${when(meshfu, R.to)}, for all devices? This cannot be undone.`
    if (!confirm(ask)) return
    const out = await attempt(() => api('/api/tak-replay/erase', 'POST', all ? { all: true } : { from: R.from, to: R.to }))
    if (out) { v = out.view; say(`Points erased: ${out.erased.points}. Events erased: ${out.erased.events}.`); xml = {}; load(); loadEvents() }
  }
  const kept = $derived(v ? ['positions', 'chat', 'alerts', 'events'].filter((k) => v.conf.kinds[k]) : [])
  const KEPT: Record<string, string> = { positions: 'Positions', chat: 'Chat', alerts: 'Alerts', events: 'Other events' }
</script>

<div class="page">
  <h2>TAK record and replay</h2>
  {#if !v}<p class="soft">Loading…</p>
  {:else}
    <div class="card notice small">
      <p><strong>Recording keeps where people's devices were and, if chosen, what they wrote to everyone.</strong></p>
      <p>Operators and administrators of this server can read the whole record. Viewers see only which devices were recorded and the time the record spans.</p>
      <p>{v.conf.days === 1 ? `The record is kept for 1 day and may hold up to ${v.conf.max_mb} MB; the oldest part goes first. An administrator can erase a time span or everything at any time, below.` : `The record is kept for ${v.conf.days} days and may hold up to ${v.conf.max_mb} MB; the oldest part goes first. An administrator can erase a time span or everything at any time, below.`}</p>
      <p>Private messages between devices never reach this plugin, so they are never recorded.</p>
      <p>Disabling this plugin stops recording but does not erase the record. Erase it first if it should not be kept.</p>
    </div>

    <div class="card">
      <div class="row wrap"><span class="state" class:on={v.conf.on}>{v.conf.on ? 'Recording is on' : 'Recording is off'}</span>
        {#if v.conf.on}{#if kept.length}<span class="small soft">Recorded:</span>{#each kept as k (k)}<span class="kind small">{KEPT[k]}</span>{/each}{:else}<span class="small soft">Nothing is chosen to be recorded.</span>{/if}{/if}</div>
      {#if v.span}
        <p class="small">{`The record runs from ${when(meshfu, v.span.from)} to ${when(meshfu, v.span.to)}.`}</p>
        <p class="small soft">{`Devices: ${v.count.devices}. Points: ${v.count.points}. Events: ${v.count.events}. Size: ${mb(v.size.bytes)} of ${mb(v.size.max)} MB.`}</p>
      {:else}<p class="small soft">{v.conf.on ? 'Nothing is recorded yet. Devices are recorded while they are connected to this server.' : 'The record is empty.'}</p>{/if}
      {#if !v.conf.on && !admin}<p class="small soft">An administrator can enable recording.</p>{/if}
    </div>

    {#if operator}
      <div class="card">
        <h3>Replay</h3>
        <div class="row wrap span">
          <label>From <input type="datetime-local" step="1" bind:value={fromText} onchange={typed} /></label>
          <label>To <input type="datetime-local" step="1" bind:value={toText} onchange={typed} /></label>
        </div>
        <div class="row wrap picks">
          <button class="mini" onclick={() => last(1)}>Last hour</button><button class="mini" onclick={() => last(6)}>Last 6 hours</button><button class="mini" onclick={() => last(24)}>Last 24 hours</button>
          <button class="mini" onclick={whole} disabled={!v.span}>Whole record</button>
        </div>
        <p class="small soft">The two boxes use this device's time zone.</p>
        <Controls {meshfu} />
        <p class="small soft">{R.uids.length ? (R.uids.length === 1 ? 'Replaying 1 chosen device.' : `Replaying ${R.uids.length} chosen devices.`) : 'Replaying all devices. Choose some in the list of devices to replay only those.'}</p>
        {#if R.error}<p class="small bad">{R.error}</p>{/if}
        <div class="row wrap">
          <label class="tick"><input type="checkbox" checked={R.shown} onchange={(e) => onMap(e.currentTarget.checked)} disabled={!v.draw} /> Show on the map</label>
          <button class="mini" onclick={center} disabled={!R.shown || !R.center}>Center the map on it</button>
          {#if v.conf.share && v.draw}<label class="tick"><input type="checkbox" checked={R.sharing} onchange={(e) => shareIt(e.currentTarget.checked)} /> Show it to everyone</label>{/if}
        </div>
        {#if !v.draw}
          <p class="small soft">To see the replay on the map, this plugin must be allowed to draw on the map.</p>
          {#if admin}<button class="mini" onclick={() => meshfu.open({ permissions: true })}>Open this plugin's permissions</button>{/if}
        {:else}
          <p class="small soft">On the map, each device's trail runs from the start of the time span to the moment shown, with the device's name at its place. A device that had left, or had not reported for ten minutes, is drawn in gray. The controls are also beside the map.</p>
        {/if}
        {#if v.conf.share && v.draw}<p class="small soft">"Show it to everyone" draws this replay on the map layer "Shared replay", which everyone signed in can turn on, viewers too. Their maps draw it again when they move the map. It ends ten minutes after you last moved it.</p>{/if}
        {#if v.shared}<p class="small">{`${v.shared.by} is showing a replay to everyone, at ${when(meshfu, v.shared.at)}.`}</p>{/if}
        {#if R.thinned}<p class="small soft">Long trails are drawn with fewer points than were recorded. The files hold every point.</p>{/if}
        {#if R.more}<p class="small soft">{`Only the ${v.limits.devices} devices with the most points are drawn. Choose devices to see others.`}</p>{/if}

        <h4>Chat and alerts near this moment</h4>
        {#if R.near.length}
          <div class="scroll short"><table class="small">
            <thead><tr><SortTh s={nearSort} key="t" /><SortTh s={nearSort} key="name" /><SortTh s={nearSort} key="kind" /><SortTh s={nearSort} key="words" /></tr></thead>
            <tbody>{#each nearSort.sort(R.near) as e (e.id)}
              <tr class:later={e.t > R.at}><td translate="no">{when(meshfu, e.t)}</td><td class="name" translate="no">{e.name}</td><td>{KIND[e.kind] || e.kind}</td><td class="words" translate="no">{words(e)}</td></tr>
            {/each}</tbody>
          </table></div>
          <p class="small soft">Lines and alerts within five minutes before and after the moment shown. Those after it are in lighter text.</p>
        {:else}<p class="small soft">{R.to > R.from ? 'No lines or alerts within five minutes of this moment.' : 'Choose a time span to replay.'}</p>{/if}

        <h4>Files</h4>
        <div class="row wrap">
          <button onclick={() => download('gpx')} disabled={!(R.to > R.from)}>Download GPX</button>
          <button onclick={() => download('kml')} disabled={!(R.to > R.from)}>Download KML</button>
        </div>
        <p class="small soft">The files cover the time span and the devices chosen. GPX holds one track for each device; KML holds the trails and the events as placemarks. Each download is written to the audit log.</p>
      </div>
    {/if}

    <div class="card">
      <h3>{devices.length === 1 ? 'Devices recorded (1)' : `Devices recorded (${devices.length})`}</h3>
      {#if devices.length}
        <div class="scroll"><table class="small">
          <thead><tr>{#if operator}<th></th>{/if}<SortTh s={devSort} key="name" /><SortTh s={devSort} key="team" /><SortTh s={devSort} key="first" /><SortTh s={devSort} key="last" /><SortTh s={devSort} key="points" /></tr></thead>
          <tbody>{#each devSort.sort(devices) as d (d.uid)}
            <tr>{#if operator}<td><input type="checkbox" checked={R.uids.includes(d.uid)} onchange={() => toggle(d.uid)} aria-label="Select this device for replay and download" /></td>{/if}
              <td class="name" translate="no" title={d.uid}>{d.name}</td><td translate="no">{d.team}</td><td translate="no">{when(meshfu, d.first)}</td><td translate="no">{when(meshfu, d.last)}</td><td>{d.points}</td></tr>
          {/each}</tbody>
        </table></div>
        {#if operator}<div class="row wrap"><span class="small soft">Select devices to replay and download only those. With none selected, all are included.</span>{#if R.uids.length}<button class="mini" onclick={() => { choose([]); loadEvents() }}>Select none</button>{/if}</div>{/if}
      {:else}<p class="small soft">No device is in the record.</p>{/if}
    </div>

    {#if operator}
      <div class="card">
        <div class="row wrap"><h3 class="grow" style="margin:0">Events</h3>
          <label class="pickkind">Kind <select bind:value={kind} onchange={loadEvents}><option value="">All</option>{#each Object.entries(KIND) as [k, name] (k)}<option value={k}>{name}</option>{/each}</select></label></div>
        {#if events.length}
          <div class="scroll"><table class="small">
            <thead><tr><SortTh s={eventSort} key="t" /><SortTh s={eventSort} key="name" /><SortTh s={eventSort} key="kind" /><SortTh s={eventSort} key="words" /></tr></thead>
            <tbody>{#each eventSort.sort(events) as e (e.id)}
              <tr><td translate="no">{when(meshfu, e.t)}</td><td class="name" translate="no">{e.name}</td><td>{KIND[e.kind] || e.kind}</td>
                <td class="words"><span translate="no">{words(e)}</span>{#if e.xml} <button class="mini" onclick={() => showXml(e)}>{xml[e.id] != null ? 'Hide XML' : 'Show XML'}</button>{/if}</td></tr>
              {#if xml[e.id] != null}<tr><td colspan="4"><pre translate="no">{xml[e.id]}</pre></td></tr>{/if}
            {/each}</tbody>
          </table></div>
          {#if more}<p class="small soft">Only the newest 500 events of this time span are listed. Choose a shorter span to see earlier ones.</p>{/if}
        {:else}<p class="small soft">{R.to > R.from ? 'No events in this time span for the devices chosen.' : 'Choose a time span above.'}</p>{/if}
        <p class="small soft">This list shows what was said to everyone, alerts and their cancellations, devices leaving, and other events for everyone, for the time span and the devices chosen above.</p>
      </div>
    {/if}

    {#if admin && s}
      <div class="card">
        <h3>Settings</h3>
        <label class="tick"><input type="checkbox" bind:checked={s.on} /> Enable recording</label>
        <p class="small soft">While this is off, nothing is recorded. Tell the people whose devices connect to this server before you enable it.</p>
        <h4>What is recorded</h4>
        <label class="tick"><input type="checkbox" bind:checked={s.kinds.positions} /> Positions: where each device reports it is, with course, speed and battery, and when it leaves</label>
        <label class="tick"><input type="checkbox" bind:checked={s.kinds.alerts} /> Alerts and their cancellations</label>
        <label class="tick"><input type="checkbox" bind:checked={s.kinds.chat} /> Chat: the lines said to everyone</label>
        <label class="tick"><input type="checkbox" bind:checked={s.kinds.events} /> Other events for everyone, such as markers and drawings, with their XML</label>
        <p class="small soft">A device's position is kept when it moved about 10 m, or 60 seconds after the last one kept, so a device standing still does not fill the record.</p>
        <div class="row wrap span">
          <label>Days kept <input type="number" min={v.limits.days[0]} max={v.limits.days[1]} step="1" bind:value={s.days} /></label>
          <label>Maximum record size (MB) <input type="number" min={v.limits.max_mb[0]} max={v.limits.max_mb[1]} step="1" bind:value={s.max_mb} /></label>
        </div>
        <p class="small soft">What is older than the days kept is dropped, and the oldest part is dropped first when the record grows past its size.</p>
        <label class="tick"><input type="checkbox" bind:checked={s.share} /> Enable the map layer "Shared replay"</label>
        <p class="small soft">An operator can then show a replay to everyone signed in, viewers too, on a map layer they turn on under Layers. While this is off, only operators and administrators see positions.</p>
        <div class="row"><button class="primary" onclick={save}>Save</button></div>

        <h4>Erase</h4>
        <p class="small soft">Erasing cannot be undone. Each erasure is written to the audit log with your name.</p>
        <div class="row wrap"><button class="danger" onclick={() => erase(false)} disabled={!(R.to > R.from)}>Erase the time span chosen above</button><button class="danger" onclick={() => erase(true)}>Erase everything</button></div>
        <p class="small soft">A time span is erased for all devices, whichever are selected.</p>
      </div>
    {/if}
  {/if}
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; max-width: 58em; min-width: 0; }
  .card { min-width: 0; } .card p { margin: 0.35em 0; } h4 { margin: 0.9em 0 0.3em; font-size: 0.95em; }
  .wrap { flex-wrap: wrap; }
  .notice { border-left: 3px solid var(--accent); }
  .state { font-weight: 600; color: var(--soft); } .state.on { color: var(--ok); }
  .kind { border: 1px solid var(--line); border-radius: 999px; padding: 0.05em 0.6em; }
  .span label { flex: 1 1 12em; margin: 0.3em 0; min-width: 0; }
  .picks { margin: 0.3em 0; gap: 0.4em; }
  .mini { padding: 0.15em 0.6em; font-size: 0.85em; }
  .tick { display: flex; gap: 0.45em; align-items: flex-start; margin: 0.35em 0; color: var(--ink); font-size: 1em; } .tick input { margin-top: 0.2em; }
  .pickkind { display: inline-flex; gap: 0.4em; align-items: center; margin: 0; } .pickkind select { width: auto; }
  .scroll { overflow: auto; max-height: 60vh; margin: 0.4em 0; } .scroll.short { max-height: 16em; }
  table { width: 100%; border-collapse: collapse; }
  table :global(th) { text-align: left; position: sticky; top: 0; background: var(--panel); color: var(--soft); }
  table :global(th), td { padding: 0.25em 0.8em 0.25em 0; border-bottom: 1px solid var(--line); vertical-align: top; }
  table :global(th[aria-sort='ascending']), table :global(th[aria-sort='descending']) { color: var(--accent); }
  td.words { overflow-wrap: anywhere; min-width: 7em; } td.name { overflow-wrap: anywhere; min-width: 4em; }
  tr.later td { color: var(--soft); }
  pre { margin: 0; max-height: 14em; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; font-size: 0.9em; background: var(--bg); border: 1px solid var(--line); border-radius: 6px; padding: 0.5em; }
</style>
