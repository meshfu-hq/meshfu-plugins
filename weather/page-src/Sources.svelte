<script lang="ts">
  // Weather maps added by an administrator: map tiles (XYZ) or a map service (WMS), from a preset or typed in.
  // Everyone sees the list and the legends; administrators add, test, change and remove. Layers lists them on the map.
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  let { meshfu, admin }: { meshfu: any; admin: boolean } = $props()
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  const say = (t: string) => meshfu.say(t)
  const clock = (t: number) => meshfu.format.clock(t)

  let got = $state<any>(null), form = $state<any>(null), tested = $state<any>(null), busy = $state(false), legendOf = $state('')
  async function load() { got = await api('/api/weather/sources').catch((e: any) => { say(e?.message || String(e)); return null }) }
  load()

  const BLANK = { name: '', kind: 'xyz', url: '', layers: '', style: '', key: '', forget_key: false, loop: 'none', loop_h: 2, opacity: 0.6, minzoom: 0, maxzoom: 10,
    refresh_min: 10, rate: 60, credit: '', legend: '', preset: null, key_set: false }
  const KIND: Record<string, string> = { xyz: 'Map tiles (XYZ)', wms: 'Map service (WMS)' }
  const LOOP: Record<string, string> = { none: 'No', wms: 'Yes, times from the map service', rainviewer: 'Yes, RainViewer frames' }

  function startNew() { form = { ...BLANK }; tested = null }
  function edit(s: any) { form = { ...BLANK, ...s, key: '', forget_key: false, legend: s.legend_url || '', refresh_min: Math.round(s.refresh_s / 60) }; tested = null }
  function fromPreset(id: string) {
    const p = got?.presets?.find((x: any) => x.preset === id)
    const keep = { id: form?.id, key_set: form?.key_set }
    form = p ? { ...BLANK, ...p, ...keep, key: '', refresh_min: Math.round(p.refresh_s / 60) } : { ...BLANK, ...keep }
    tested = null
  }
  const preset = $derived(form?.preset ? got?.presets?.find((x: any) => x.preset === form.preset) : null)
  const needsKey = $derived(!!form && /\{key\}/.test(form.url || ''))
  function body() {
    const { refresh_min, key_set, allowed, legend_url, terms, terms_url, group, needs_key, host, ...rest } = form
    return { ...rest, refresh_s: Math.round(+refresh_min * 60) }
  }
  async function test() {
    busy = true; tested = null
    try { tested = await api('/api/weather/sources/test', 'POST', body()) } catch (e: any) { tested = { problem: e?.message || String(e) } }
    busy = false
  }
  async function save() {
    busy = true
    try {
      await api(form.id ? `/api/weather/sources/${form.id}` : '/api/weather/sources', form.id ? 'PUT' : 'POST', body())
      say('Saved. The map lists it under Layers, Weather.'); form = null; tested = null; await load()
    } catch (e: any) { say(e?.message || String(e)) }
    busy = false
  }
  async function remove(s: any) {
    if (!confirm(`Remove the weather map "${s.name}" for everyone?`)) return
    try {
      const out = await api(`/api/weather/sources/${s.id}`, 'DELETE')
      say(out.listed_until_restart ? 'Removed. Its name stays in Layers until MeshFu restarts, showing nothing.' : 'Removed.')
      if (legendOf === s.id) legendOf = ''
      await load()
    } catch (e: any) { say(e?.message || String(e)) }
  }
  // the list sorts by anything it shows, either way
  const sort = sorter<any>('weather-sources', {
    name: { label: 'Name', get: (s) => s.name },
    kind: { label: 'Type', get: (s) => KIND[s.kind] },
    loop: { label: 'Past frames', get: (s) => LOOP[s.loop] },
    credit: { label: 'Credit', get: (s) => s.credit },
    allowed: { label: 'Allowed', get: (s) => (s.allowed ? 1 : 0), kind: 'number' },
  }, 'name')
  const groups = $derived([...new Set((got?.presets || []).map((p: any) => p.group))] as string[])
</script>

<div class="card">
  <div class="row"><h3 class="grow">More weather maps</h3>{#if admin && !form}<button onclick={startNew}>Add a weather map</button>{/if}</div>
  <p class="small soft">Weather maps from other services, added by an administrator. Each is listed under Layers on the map. Those with past frames can be played as a loop from the Weather box on the map.</p>
  {#if !got}<p class="soft">Loading…</p>
  {:else if !got.sources.length}<p class="soft">{admin ? 'None added yet.' : 'None added yet. An administrator can add some.'}</p>
  {:else}
    <div class="hscroll"><table>
      <thead><tr><SortTh s={sort} key="name" /><SortTh s={sort} key="kind" /><SortTh s={sort} key="loop" /><SortTh s={sort} key="credit" /><SortTh s={sort} key="allowed" />{#if admin}<th></th>{/if}</tr></thead>
      <tbody>{#each sort.sort(got.sources) as s (s.id)}
        <tr>
          <td><span translate="no">{s.name}</span>{#if s.legend}<br /><button class="mini" onclick={() => (legendOf = legendOf === s.id ? '' : s.id)}>{legendOf === s.id ? 'Hide legend' : 'Legend'}</button>{/if}</td>
          <td>{KIND[s.kind]}</td><td>{LOOP[s.loop]}</td><td class="small" translate="no">{s.credit}</td>
          <td>{#if s.allowed}<span>Yes</span>{:else}<span class="bad">Not yet</span>{/if}</td>
          {#if admin}<td class="acts"><button class="mini" onclick={() => edit(s)}>Change</button><button class="mini" onclick={() => remove(s)}>Remove</button></td>{/if}
        </tr>
        {#if legendOf === s.id}<tr><td colspan={admin ? 6 : 5}><img class="legend" src={`/api/weather/sources/${s.id}/legend`} alt="Legend" onerror={(e) => ((e.currentTarget as HTMLElement).style.display = 'none')} /></td></tr>{/if}
      {/each}</tbody>
    </table></div>
    {#if got.sources.some((s: any) => !s.allowed)}
      <p class="small soft">A map marked "Not yet" is on a host this plugin may not fetch from. Allow it in the plugin's permissions.</p>
      {#if admin}<button class="mini" onclick={() => meshfu.open({ permissions: true })}>Open the Weather plugin's permissions</button>{/if}
    {/if}
  {/if}

  {#if admin && form}
    <form class="form" onsubmit={(e) => { e.preventDefault(); save() }}>
      <h4>{form.id ? 'Change a weather map' : 'Add a weather map'}</h4>
      <label for="ws-preset">Start from</label>
      <select id="ws-preset" value={form.preset || ''} onchange={(e) => fromPreset(e.currentTarget.value)}>
        <option value="">Nothing: type in the service's details</option>
        {#each groups as g}<optgroup label={g}>{#each got.presets.filter((p: any) => p.group === g) as p}<option value={p.preset}>{p.name}</option>{/each}</optgroup>{/each}
      </select>
      {#if preset}
        <p class="small terms">{preset.terms}</p>
        <p class="small"><a href={preset.terms_url} target="_blank" rel="noopener noreferrer">The service's own terms</a></p>
        {#if !preset.allowed}<p class="small bad">This plugin may not fetch from this service yet. Allow it in the plugin's permissions, then test.</p>{/if}
      {/if}
      <label for="ws-name">Name</label><input id="ws-name" bind:value={form.name} maxlength="80" required />
      <label for="ws-kind">Type</label>
      <select id="ws-kind" bind:value={form.kind}><option value="xyz">Map tiles (XYZ)</option><option value="wms">Map service (WMS)</option></select>
      <label for="ws-url">Address</label>
      <input id="ws-url" bind:value={form.url} required placeholder={form.kind === 'xyz' ? 'https://example.org/tiles/{z}/{x}/{y}.png' : 'https://example.org/wms'} />
      {#if form.kind === 'xyz'}
        <p class="small soft">{'Put {z}, {x} and {y} where the zoom level and the map square go, and {key} where a key goes.'}</p>
      {:else}
        <p class="small soft">The service's address, without the request. An address copied from a GetMap request also works: its layers are taken from it.</p>
        <label for="ws-layers">Layers</label><input id="ws-layers" bind:value={form.layers} placeholder="RADAR_1KM_RRAI" />
        <label for="ws-style">Style (optional)</label><input id="ws-style" bind:value={form.style} />
      {/if}
      {#if needsKey || form.key_set}
        <label for="ws-key">Key</label>
        <input id="ws-key" type="password" autocomplete="off" bind:value={form.key} placeholder={form.key_set ? 'Saved. Type a new one to replace it.' : 'Your key from the service'} />
        {#if form.key_set}<label class="check"><input type="checkbox" bind:checked={form.forget_key} /> Forget the saved key</label>{/if}
        <p class="small soft">The key is kept encrypted on this server and never shown again. It is sent only to the host it was saved for: when the address names another host, enter the key again.</p>
      {/if}
      <label for="ws-loop">Past frames</label>
      <select id="ws-loop" bind:value={form.loop}>
        <option value="none">No loop</option>
        {#if form.kind === 'wms'}<option value="wms">Times from the map service</option>{/if}
        {#if form.kind === 'xyz'}<option value="rainviewer">RainViewer frames</option>{/if}
      </select>
      {#if form.loop !== 'none'}<label for="ws-hours">Hours of past frames</label><input id="ws-hours" type="number" min="1" max="6" bind:value={form.loop_h} />{/if}
      <div class="grid">
        <div><label for="ws-min">Smallest zoom</label><input id="ws-min" type="number" min="0" max="22" bind:value={form.minzoom} /></div>
        <div><label for="ws-max">Largest zoom</label><input id="ws-max" type="number" min="0" max="22" bind:value={form.maxzoom} /></div>
        <div><label for="ws-op">Opacity</label><input id="ws-op" type="number" min="0.1" max="1" step="0.1" bind:value={form.opacity} /></div>
        <div><label for="ws-ref">Refresh every (minutes)</label><input id="ws-ref" type="number" min="1" max="1440" bind:value={form.refresh_min} /></div>
        <div><label for="ws-rate">Requests a minute, at most</label><input id="ws-rate" type="number" min="1" max="600" bind:value={form.rate} /></div>
      </div>
      <label for="ws-credit">Credit</label><input id="ws-credit" bind:value={form.credit} maxlength="160" required placeholder="As the service asks to be credited" />
      <label for="ws-legend">Legend picture address (optional)</label><input id="ws-legend" bind:value={form.legend} />
      {#if form.kind === 'wms'}<p class="small soft">Left empty, the map service's own legend is used.</p>{/if}
      {#if tested}
        {#if tested.problem}<p class="bad small">{tested.problem}</p>
        {:else}
          <p class="small">The service answered with a picture.</p>
          {#if tested.frames}<p class="small">{`Past frames: ${tested.frames}, from ${clock(tested.first)} to ${clock(tested.last)}.`}</p>{/if}
          {#if tested.preview}<img class="preview" src={tested.preview} alt="What the service sent" />{/if}
        {/if}
      {/if}
      <div class="row"><button type="button" onclick={test} disabled={busy}>Test</button><button disabled={busy}>{form.id ? 'Save' : 'Add'}</button><button type="button" onclick={() => { form = null; tested = null }}>Cancel</button></div>
    </form>
  {/if}
</div>

<style>
  .hscroll { overflow-x: auto; } table { border-collapse: collapse; width: 100%; } td, table :global(th) { padding: 0.2em 0.4em; text-align: left; vertical-align: top; }
  .acts { white-space: nowrap; } .legend { max-width: 100%; background: #fff; padding: 0.3em; border-radius: 4px; }
  .form { display: flex; flex-direction: column; gap: 0.25em; margin-top: 0.8em; border-top: 1px solid var(--line); padding-top: 0.6em; }
  .form input:not([type='checkbox']), .form select { width: 100%; box-sizing: border-box; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(10em, 1fr)); gap: 0.4em; }
  .check { display: flex; gap: 0.4em; align-items: center; } .terms { border-left: 3px solid var(--soft); padding-left: 0.5em; }
  .preview { max-width: 256px; width: 100%; border: 1px solid var(--line); background: repeating-conic-gradient(#ddd 0 25%, #fff 0 50%) 0 0 / 16px 16px; }
</style>
