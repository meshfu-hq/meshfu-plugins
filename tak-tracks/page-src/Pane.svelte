<script lang="ts">
  // The Tracks to TAK plugin's pane: which of the things MeshFu already tracks (aircraft, ships, APRS stations and
  // trackers from feeds) are shown to the TAK devices connected to this server, within which limits, and what is
  // being shown now. Everyone signed in reads it; administrators change it.
  // (a plugin: it reaches MeshFu only through `meshfu`, the page interface, version 2)
  import { onMount } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const say = (t: string) => meshfu.say(t)
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  const admin = $derived(meshfu.me().role === 'admin')
  // times and distances the way this person set them (a page in a locked frame has no meshfu.format: plain ones then)
  const ago = (t: number) => meshfu.format?.ago ? meshfu.format.ago(t) : Math.max(0, Math.round((Date.now() / 1000 - t) / 60)) + ' min ago'
  const dist = (km: number) => meshfu.format?.dist ? meshfu.format.dist(km * 1000) : km.toFixed(km < 10 ? 1 : 0) + ' km'

  // the three sources that come from radios; the words are whole sentences, so that each can be translated
  const RADIO_SOURCES = [
    { id: 'aircraft', title: 'Aircraft', enable: 'Enable aircraft', pick: 'Aircraft radios to read',
      noPlugin: 'The Aircraft and ships plugin is not installed or is disabled, so there are no aircraft to show.',
      noRadio: 'No aircraft radio has been added yet. Add one under Radios.',
      about: 'Aircraft are shown as neutral civil aircraft, and as helicopters when their category or type says so. Each one is sent again every 30 seconds.' },
    { id: 'ships', title: 'Ships', enable: 'Enable ships', pick: 'Ship radios to read',
      noPlugin: 'The Aircraft and ships plugin is not installed or is disabled, so there are no ships to show.',
      noRadio: 'No ship radio has been added yet. Add one under Radios.',
      about: 'Ships are shown as neutral ships, with a more exact kind where their ship type is clear. Each one is sent again every 60 seconds.' },
    { id: 'aprs', title: 'APRS stations', enable: 'Enable APRS stations', pick: 'APRS radios to read',
      noPlugin: 'The APRS plugin is not installed or is disabled, so there are no APRS stations to show.',
      noRadio: 'No APRS radio has been added yet. Add one under Radios.',
      about: 'APRS stations are shown as neutral ground units. Each one is sent again every 2 minutes.' },
  ]
  const TITLES: Record<string, string> = { aircraft: 'Aircraft', ships: 'Ships', aprs: 'APRS stations', trackers: 'Trackers' }

  let v = $state<any>(null), c = $state<any>(null), dirty = $state(false), busy = $state(false)
  let add = $state<any>({ name: '', url: '', minutes: 10, ours: false, on: false })
  let edit = $state<Record<string, any>>({})
  let wait: ReturnType<typeof setTimeout>

  // what the server says; the forms keep what is being typed until it is saved (a change to a feed leaves the rest as typed)
  function take(out: any, fresh = false) {
    v = out
    if (fresh || !dirty || !c) { c = JSON.parse(JSON.stringify(out.conf)); dirty = false }
    const next: Record<string, any> = {}
    for (const f of out.feeds) next[f.id] = (!fresh && edit[f.id]) || { name: f.name, on: f.on, ours: f.ours, minutes: f.minutes, url: '' }
    edit = next
  }
  async function load() { const out = await attempt(() => api('/api/tak-tracks')); if (out) take(out) }
  onMount(() => {
    load()
    const soon = () => { clearTimeout(wait); wait = setTimeout(load, 600) }
    const off = meshfu.on?.('changed', soon), offGranted = meshfu.on?.('granted', soon)
    const timer = setInterval(() => { if (document.visibilityState === 'visible') load() }, 30000)
    return () => { off?.(); offGranted?.(); clearInterval(timer); clearTimeout(wait) }
  })

  async function save() {
    busy = true
    const out = await attempt(() => api('/api/tak-tracks', 'PUT', c))
    busy = false
    if (out) { take(out, true); say('Saved.') }
  }
  function toggleRadio(source: string, id: string) {
    const have: string[] = c[source].radios
    c[source].radios = have.includes(id) ? have.filter((x) => x !== id) : [...have, id]
    dirty = true
  }
  async function addFeed() {
    const out = await attempt(() => api('/api/tak-tracks/feeds', 'POST', add))
    if (out) { add = { name: '', url: '', minutes: 10, ours: false, on: false }; take(out); say('Feed added.') }
  }
  async function saveFeed(f: any) {
    const e = edit[f.id]
    const out = await attempt(() => api('/api/tak-tracks/feeds/' + f.id, 'PUT', { name: e.name, on: e.on, ours: e.ours, minutes: e.minutes, url: e.url || undefined }))
    if (out) { delete edit[f.id]; take(out); say('Saved.') }
  }
  async function removeFeed(f: any) {
    if (!confirm(`Remove the feed "${f.name}"? Its trackers are taken off the TAK devices' maps.`)) return
    const out = await attempt(() => api('/api/tak-tracks/feeds/' + f.id, 'DELETE'))
    if (out) { take(out); say('Removed.') }
  }

  const shownSort = sorter<any>('tak-tracks-shown', {
    name: { label: 'Name', get: (t) => t.name },
    kind: { label: 'Kind', get: (t) => t.kind },
    km: { label: 'Distance', get: (t) => t.km, kind: 'number' },
    heard: { label: 'Heard', get: (t) => t.heard, kind: 'time' },
    from: { label: 'Source', get: (t) => t.from },
  }, 'km')
  const feedSort = sorter<any>('tak-tracks-feeds', {
    name: { label: 'Name', get: (f) => f.name },
    on: { label: 'Enabled', get: (f) => f.on, kind: 'flag' },
    ours: { label: 'Ours', get: (f) => f.ours, kind: 'flag' },
    minutes: { label: 'Minutes between fetches', get: (f) => f.minutes, kind: 'number' },
    fetched: { label: 'Last fetched', get: (f) => f.fetched, kind: 'time' },
    names: { label: 'Names read', get: (f) => f.names, kind: 'number' },
    host: { label: 'Host', get: (f) => f.host },
  }, 'name')
  const rows = $derived(shownSort.sort(v?.shown || []))
  const feeds = $derived(feedSort.sort(v?.feeds || []))
  const needsPlace = $derived(!!v && !v.here && ['aircraft', 'ships', 'aprs', 'trackers'].some((s) => v.conf[s].on && v.conf[s].km > 0))
  const count = (s: string) => { const n = v.sources[s]; return n.found > n.shown ? `${TITLES[s]}: ${n.shown} of ${n.found} within the limits` : `${TITLES[s]}: ${n.shown}` }
</script>

<div class="page">
  <h2>Tracks to TAK</h2>
  {#if !v || !c}<p class="soft">Loading…</p>
  {:else}
    <p class="small soft lead">People on TAK devices connected to this server see what MeshFu already tracks as moving markers on their maps: aircraft, ships, APRS stations and trackers. MeshFu's own mesh nodes are shown to them by the TAK devices plugin and are not repeated here.</p>
    {#if v.missing.length}<div class="card warn small"><strong>{`Permissions needed (Plugins › Tracks to TAK): ${v.missing.join('; ')}.`}</strong> <span>Those sources show nothing until you allow them.</span>
      {#if admin}<button class="link" onclick={() => meshfu.open?.({ permissions: true })}>Permissions…</button>{/if}</div>{/if}
    {#if !v.running}<div class="card warn small">MeshFu was dark when it started, so nothing is shown yet. Tracks start when MeshFu is no longer dark.</div>{/if}
    {#if v.dark}<div class="card warn small">MeshFu is dark, so tracker feeds are not fetched.</div>{/if}
    {#if needsPlace}<div class="card warn small">This server's position is not known here, so a distance limit cannot be measured: sources with a distance limit show nothing. Set the server's position, or set the limit to 0 for no limit.</div>{/if}
    {#if v.problem}<div class="card warn small">{v.problem}</div>{/if}

    <div class="card">
      <div class="row wrap"><h3 class="grow" style="margin:0">{v.total === 1 ? 'Shown now (1 track)' : `Shown now (${v.total} tracks)`}</h3></div>
      <div class="counts small">{#each ['aircraft', 'ships', 'aprs', 'trackers'] as s (s)}<span class="count">{count(s)}</span>{/each}</div>
      <!-- on a narrow screen each track is a small block without headings: the Sort menu stands in for them -->
      <div class="narrow"><SortPick s={shownSort} /></div>
      <div class="scroll"><table class="small">
        <thead><tr><SortTh s={shownSort} key="name" /><SortTh s={shownSort} key="kind" /><SortTh s={shownSort} key="km" /><SortTh s={shownSort} key="heard" /><SortTh s={shownSort} key="from" /></tr></thead>
        <tbody>{#each rows.slice(0, 1000) as t (t.id)}
          <tr><td class="name" translate="no">{t.name}</td><td>{t.kind}</td><td class="short">{t.km == null ? '' : dist(t.km)}</td><td class="short soft">{ago(t.heard)}</td><td translate="no">{t.from}</td></tr>
        {:else}<tr><td colspan="5" class="soft">Nothing is being shown.</td></tr>{/each}</tbody>
      </table></div>
      <p class="small soft">Tracks go to every TAK device connected to this server. While MeshFu is connected to an outside TAK server, they go to that server too.</p>
    </div>

    <!-- svelte-ignore a11y_no_static_element_interactions -->
    <div class="card" oninput={() => (dirty = true)} onchange={() => (dirty = true)}>
      <h3>Sources</h3>
      <p class="small soft">Every source starts disabled. A track is shown while it is within the distance limit and was heard within the time set, the nearest first when there are too many. A distance limit of 0 means no limit.</p>
      {#each RADIO_SOURCES as s (s.id)}
        <fieldset disabled={!admin}>
          <legend>{s.title}</legend>
          <label class="tick"><input type="checkbox" bind:checked={c[s.id].on} /> <span>{s.enable}</span></label>
          {#if !v.sources[s.id].plugin}<p class="small note">{s.noPlugin}</p>
          {:else if !v.sources[s.id].radios.length}<p class="small note">{s.noRadio}</p>{/if}
          {#if v.sources[s.id].radios.length}
            <div class="pick" role="group" aria-label={s.pick}>
              <span class="small soft">Radios</span>
              {#each v.sources[s.id].radios as r (r.id)}
                <label class="tick"><input type="checkbox" checked={c[s.id].radios.includes(r.id)} onchange={() => toggleRadio(s.id, r.id)} /> <span translate="no">{r.label}</span></label>
              {/each}
              <span class="small soft">With none selected, all of them are read.</span>
            </div>
          {/if}
          <div class="limits">
            <label>Distance limit (km) <input type="number" min="0" max={v.limits.km} step="1" bind:value={c[s.id].km} /></label>
            <label>Heard within (minutes) <input type="number" min="1" max={v.limits.minutes} step="1" bind:value={c[s.id].minutes} /></label>
            <label>Maximum shown <input type="number" min="1" max={v.limits.most} step="1" bind:value={c[s.id].most} /></label>
          </div>
          <p class="small soft">{s.about}</p>
        </fieldset>
      {/each}
      <fieldset disabled={!admin}>
        <legend>Trackers</legend>
        <label class="tick"><input type="checkbox" bind:checked={c.trackers.on} /> <span>Enable tracker feeds</span></label>
        <div class="limits">
          <label>Distance limit (km) <input type="number" min="0" max={v.limits.km} step="1" bind:value={c.trackers.km} /></label>
          <label>Reported within (minutes) <input type="number" min="1" max={v.limits.minutes} step="1" bind:value={c.trackers.minutes} /></label>
          <label>Maximum shown <input type="number" min="1" max={v.limits.most} step="1" bind:value={c.trackers.most} /></label>
        </div>
        <p class="small soft">Trackers come from the feeds below and are shown as neutral ground units, or as friendly units for a feed marked as ours. Each one is sent again every 2 minutes.</p>
      </fieldset>
      <fieldset disabled={!admin}>
        <legend>All sources</legend>
        <div class="limits"><label>Maximum tracks shown in total <input type="number" min="1" max={v.limits.most} step="1" bind:value={c.most} /></label></div>
      </fieldset>
      {#if admin}<div class="row wrap" style="margin-top:0.6em"><button class="primary" onclick={save} disabled={busy}>Save</button>{#if dirty}<span class="small soft">Not saved yet.</span>{/if}</div>
      {:else}<p class="small soft">Only administrators change these settings.</p>{/if}
    </div>

    <div class="card">
      <h3>Tracker feeds</h3>
      <p class="small soft">A tracker feed is an address that lists points with names and times as KML or GeoJSON, such as the share feed a satellite messenger service gives its owner. MeshFu fetches each enabled feed at the interval set for it and shows the newest point of each name.</p>
      <p class="small soft">Only https addresses are fetched. Nothing is fetched while tracker feeds are disabled or while MeshFu is dark. A feed that asks for a password is not supported.</p>
      {#if feeds.length > 1}<div><SortPick s={feedSort} /></div>{/if}
      {#each feeds as f (f.id)}
        <div class="feed">
          <div class="row wrap">
            <strong translate="no">{f.name}</strong>
            <span class="small" class:good={f.on} class:soft={!f.on}>{f.on ? 'Enabled' : 'Disabled'}</span>
            {#if f.ours}<span class="small">Ours</span>{/if}
            {#if f.host}<span class="small soft" translate="no">{f.host}</span>{/if}
          </div>
          <div class="small soft facts">
            <span>{`Fetched every ${f.minutes} minutes.`}</span>
            <span>{f.fetched ? `Last fetched ${ago(f.fetched)}.` : 'Not fetched yet.'}</span>
            {#if f.names}<span>{f.names === 1 ? '1 name read.' : `${f.names} names read.`}</span>{/if}
          </div>
          {#if f.note}<div class="small" class:bad={f.ok === false}>{f.note}</div>{/if}
          {#if admin && edit[f.id]}
            <details class="small"><summary>Change</summary>
              <div class="limits">
                <label>Name <input bind:value={edit[f.id].name} maxlength="40" translate="no" /></label>
                <label>Minutes between fetches <input type="number" min={v.limits.feed_minutes[0]} max={v.limits.feed_minutes[1]} step="1" bind:value={edit[f.id].minutes} /></label>
              </div>
              <label class="wide">New address <input bind:value={edit[f.id].url} placeholder="Leave empty to keep the saved address" autocomplete="off" spellcheck="false" /></label>
              <label class="tick"><input type="checkbox" bind:checked={edit[f.id].on} /> <span>Enable this feed</span></label>
              <label class="tick"><input type="checkbox" bind:checked={edit[f.id].ours} /> <span>These trackers are ours (shown as friendly)</span></label>
              <div class="row wrap" style="margin-top:0.5em"><button class="primary" onclick={() => saveFeed(f)}>Save</button><button class="danger" onclick={() => removeFeed(f)}>Remove</button></div>
            </details>
          {/if}
        </div>
      {:else}<p class="small soft">No tracker feed has been added.</p>{/each}
      {#if admin}
        <h4>Add a feed</h4>
        <div class="limits">
          <label>Name <input bind:value={add.name} maxlength="40" placeholder="Hiking party" /></label>
          <label>Minutes between fetches <input type="number" min={v.limits.feed_minutes[0]} max={v.limits.feed_minutes[1]} step="1" bind:value={add.minutes} /></label>
        </div>
        <label class="wide">Address <input bind:value={add.url} placeholder="https://share.example.org/feed.kml" autocomplete="off" spellcheck="false" translate="no" /></label>
        <label class="tick"><input type="checkbox" bind:checked={add.on} /> <span>Enable this feed</span></label>
        <label class="tick"><input type="checkbox" bind:checked={add.ours} /> <span>These trackers are ours (shown as friendly)</span></label>
        <p class="small soft">Mark a feed as ours only when its trackers are carried by your own people. The address is kept sealed on this server and is not shown again.</p>
        <div class="row wrap"><button class="primary" onclick={addFeed}>Add feed</button></div>
      {/if}
    </div>

    <div class="card small">
      <h3>Good to know</h3>
      <p>If an aircraft, ship or APRS radio is also selected under TAK devices, its nodes appear twice on TAK maps: from here with their real kind, and from there as friendly units. Clear such a radio there.</p>
      <p>Aircraft and ships that a radio reads from an online service come under that service's terms. Read them before showing its data to other people.</p>
      <p>A parked aircraft is reported only every few minutes, so it can drop off the map for a moment with a short time limit.</p>
    </div>
  {/if}
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; max-width: 58em; min-width: 0; }
  .lead { margin: 0; }
  .wrap { flex-wrap: wrap; }
  .warn { border-color: var(--bad); }
  .good { color: var(--ok); }
  .note { color: var(--bad); margin: 0.3em 0; }
  fieldset { border: 0; border-top: 1px solid var(--line); margin: 0.8em 0 0; padding: 0.6em 0 0; min-width: 0; }
  legend { padding: 0 0.5em 0 0; font-weight: 600; color: var(--ink); }
  h4 { margin: 1em 0 0.3em; font-size: 0.95em; }
  .tick { display: flex; gap: 0.4em; align-items: center; margin: 0.3em 0; color: var(--ink); } .tick input { width: auto; margin: 0; flex: none; }
  .pick { display: flex; flex-wrap: wrap; gap: 0.2em 1em; align-items: center; margin: 0.3em 0; }
  .limits { display: flex; flex-wrap: wrap; gap: 0.4em 1em; align-items: flex-end; }
  .limits label { margin: 0.3em 0 0; flex: 1 1 8em; max-width: 13em; min-width: 0; } .limits input { width: 100%; }
  .wide { margin: 0.5em 0 0; } .wide input { width: 100%; min-width: 0; }
  .counts { display: flex; flex-wrap: wrap; gap: 0.2em 1.2em; margin: 0.4em 0; } .count { white-space: normal; }
  .facts { display: flex; flex-wrap: wrap; gap: 0 0.6em; }
  .feed { border-top: 1px solid var(--line); padding: 0.6em 0; min-width: 0; overflow-wrap: anywhere; }
  .scroll { overflow-x: auto; max-height: 60vh; overflow-y: auto; }
  table { width: 100%; border-collapse: collapse; }
  table :global(th) { text-align: left; position: sticky; top: 0; background: var(--panel); color: var(--soft); }
  table :global(th), td { padding: 0.25em 0.8em 0.25em 0; border-bottom: 1px solid var(--line); vertical-align: top; }
  table :global(th[aria-sort="ascending"]), table :global(th[aria-sort="descending"]) { color: var(--accent); }
  td { overflow-wrap: break-word; } td.name { overflow-wrap: anywhere; min-width: 6em; }
  td.short { white-space: nowrap; }
  .narrow { display: none; margin: 0.2em 0 0.4em; }
  @media (max-width: 560px) {
    .narrow { display: block; }
    table :global(thead) { display: none; }
    tbody tr { display: flex; flex-wrap: wrap; gap: 0 0.9em; padding: 0.35em 0; border-bottom: 1px solid var(--line); }
    tbody td { border: 0; padding: 0; min-width: 0; }
    tbody td.name { flex: 1 0 100%; font-weight: 600; }
  }
  .link { border: 0; background: none; padding: 0; color: var(--accent); text-align: left; }
  details { margin-top: 0.4em; } summary { cursor: pointer; color: var(--accent); }
</style>
