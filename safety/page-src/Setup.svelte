<script lang="ts">
  // Administrators: circles of people and how they are reached, which account is which contact, geofences, low battery
  // warnings, the monthly drill, answers by message, and cabin and vehicle watch (rules made in the Automation plugin).
  import { sorter } from '../../lib/sorting.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import Hint from '../../lib/Hint.svelte'
  import { untrack } from 'svelte'
  import { here, tools, zone } from './util'
  let { meshfu, v, reload }: { meshfu: any; v: any; reload: () => void } = $props()
  const { say, api, attempt, stamp } = untrack(() => tools(meshfu))
  const copy = (x: any) => JSON.parse(JSON.stringify(x))
  async function put(body: any, done = 'Saved.') { const out = await attempt(() => api('/api/safety/setup', 'PUT', { ...body, zone: zone() })); if (out) { say(done); reload() } return out }

  // ---- circles
  // the forms edit copies, taken once (and again on Cancel)
  const circlesNow = () => copy(v.circles.map((c: any) => ({ ...c, members: c.members.map((m: any) => m.id) })))
  let circles: any[] = $state(untrack(circlesNow))
  let filter = $state(''), editing = $state<string | null>(null)
  const contacts = $derived<any[]>((v.contacts || []).filter((p: any) => !filter || p.name.toLowerCase().includes(filter.toLowerCase())))
  const privates = (rid: string) => ((v.radios || []).find((r: any) => r.id === rid)?.channels || []).filter((c: any) => c.private)
  const sms = $derived((v.radios || []).some((r: any) => r.protocol === 'sms'))
  function addCircle() { const id = 'c' + Math.random().toString(36).slice(2, 9); circles.push({ id, name: '', members: [], channel: null, sms: false, notify: '' }); editing = id }
  function toggle(c: any, pid: number, on: boolean) { c.members = on ? [...c.members, pid] : c.members.filter((x: number) => x !== pid) }
  async function saveCircles() { if (await put({ circles: circles.filter((c) => c.name.trim()) }, 'Circles saved.')) editing = null }
  const circleSort = sorter<any>('safety-circles', { name: { label: 'Name', get: (c) => c.name }, n: { label: 'People', get: (c) => c.members.length, kind: 'number' } }, 'name')
  const contactName = (id: number) => (v.contacts || []).find((p: any) => p.id === id)?.name || '?'

  // ---- accounts and contacts
  // each row has its own key, and the order is taken again only when the sort choice or the number of rows changes: a row
  // being typed in keeps its place (and its focus) instead of jumping and taking the next letters into another row
  let nextKey = 0
  let links: { k: number; account: string; contact: number | '' }[] = $state(untrack(() => Object.entries(v.setup.links).map(([account, contact]) => ({ k: nextKey++, account, contact: contact as number }))))
  const linkSort = sorter<any>('safety-links', { account: { label: 'Account', get: (l) => l.account }, contact: { label: 'Contact', get: (l) => contactName(l.contact) } }, 'account')
  let linkOrder: number[] = $state([])
  $effect(() => { linkSort.key; linkSort.dir; links.length; linkOrder = untrack(() => linkSort.sort(links).map((l) => l.k)) })
  const linkRows = $derived(linkOrder.map((k) => links.find((l) => l.k === k)).filter((l) => !!l) as typeof links)
  const saveLinks = () => put({ links: Object.fromEntries(links.filter((l) => l.account.trim() && l.contact !== '').map((l) => [l.account.trim(), l.contact])) }, 'Links saved.')

  // ---- geofences
  let fences: any[] = $state(untrack(() => copy(v.setup.fences).map((f: any) => ({ ...f, k: nextKey++ }))))
  let area = $state({ name: '', where: '', radius_m: 500 })
  const areaName = (id: string) => (v.areas || []).find((a: any) => a.id === id)?.name || '?'
  const circleName = (id: string) => v.circles.find((c: any) => c.id === id)?.name || '?'
  const fenceSort = sorter<any>('safety-fences', { area: { label: 'Area', get: (f) => areaName(f.area) }, people: { label: 'Whose', get: (f) => circleName(f.people) }, on: { label: 'Enabled', get: (f) => f.on, kind: 'flag' } }, 'area')
  let fenceOrder: number[] = $state([])
  $effect(() => { fenceSort.key; fenceSort.dir; fences.length; fenceOrder = untrack(() => fenceSort.sort(fences).map((f) => f.k)) })
  const fenceRows = $derived(fenceOrder.map((k) => fences.find((f) => f.k === k)).filter((f) => !!f))
  function addFence() { fences.push({ k: nextKey++, id: '', area: v.areas[0]?.id || '', people: v.circles[0]?.id || '', tell: v.circles[0]?.id || '', when: 'both', on: true }) }
  async function addArea(e: Event) {
    e.preventDefault()
    const m = area.where.split(/[,\s]+/).filter(Boolean).map(Number)
    if (m.length !== 2 || m.some(isNaN)) return say('Enter the center as latitude, longitude. Example: 44.26, -72.58')
    if (await attempt(() => api('/api/safety/areas', 'POST', { name: area.name, lat: m[0], lon: m[1], radius_m: area.radius_m }))) { say('Area added.'); area = { name: '', where: '', radius_m: 500 }; reload() }
  }
  async function hereArea() { const p = await here(); if (p) area.where = p.lat.toFixed(5) + ', ' + p.lon.toFixed(5); else say('This device did not give its position.') }

  // ---- low battery warnings, practice, the rest
  let nudge = $state(untrack(() => copy(v.setup.nudge))), practice = $state(untrack(() => copy(v.setup.practice)))

  // ---- cabin and vehicle watch
  let watch = $state({ kind: 'vehicle', radio: '', node: '', name: '', radius_m: 150, value: -10, contains: '', notify: '', chRadio: '', chIndex: -1 })
  const WATCH: [string, string][] = [['vehicle', 'A vehicle moves from where it is parked'], ['freezer', 'A freezer gets too warm'], ['door', 'A door sensor sends a message'], ['visitor', 'Someone new is heard at the cabin']]
  const nodesOf = (rid: string) => (v.nodes || []).filter((n: any) => n.radio === rid && (watch.kind !== 'vehicle' || n.positioned))
  $effect(() => { if (!watch.radio && v.radios?.[0]) watch.radio = v.radios[0].id })
  async function addWatch(e: Event) {
    e.preventDefault()
    const body: any = { ...watch, channel: watch.chRadio && watch.chIndex >= 0 ? { radio: watch.chRadio, index: watch.chIndex } : null }
    const out: any = await attempt(() => api('/api/safety/watch', 'POST', body))
    if (out) { say(`${out.rules} rules created in Automation.`); watch.name = '' }
  }
</script>

<div class="card">
  <div class="row head wrap"><h3 class="grow">Circles</h3>{#if circles.length}<SortPick s={circleSort} />{/if}</div>
  <p class="small soft">A circle is a group of people from the contacts (Household, Our street) that check-ins, sweeps and the buttons tell. They are reached by a direct message to each person's most recently heard radio, or by one message on a private channel of theirs.</p>
  {#each circleSort.sort(circles) as c (c.id)}
    <div class="line">
      {#if editing === c.id}
        <label>Name<input bind:value={c.name} maxlength="40" placeholder="for example: Household" /></label>
        <div class="small soft">{`${c.members.length} people chosen`}</div>
        <input bind:value={filter} placeholder="Find a contact" aria-label="Find a contact" />
        <div class="pick">{#each contacts as p (p.id)}<label class="tick"><input type="checkbox" checked={c.members.includes(p.id)} onchange={(e) => toggle(c, p.id, e.currentTarget.checked)} /> <span translate="no">{p.name}</span>{#if !p.nodes}<span class="small soft">no radio</span>{/if}</label>{:else}<p class="small soft">No contacts. Add people under Contacts first.</p>{/each}</div>
        <label>How to reach them<Hint text="A direct message reaches each person's radio on its own, and their radio confirms it arrived. A private channel sends one message that only radios with the channel's key can read." /><select value={c.channel ? 'channel' : 'direct'} onchange={(e) => (c.channel = e.currentTarget.value === 'channel' ? { radio: v.radios?.[0]?.id || '', index: privates(v.radios?.[0]?.id || '')[0]?.index ?? 0 } : null)}>
          <option value="direct">A direct message to each person's radio</option><option value="channel">One message on a private channel</option></select></label>
        {#if c.channel}
          <div class="row wrap"><label class="grow">Radio<select bind:value={c.channel.radio}>{#each v.radios || [] as r (r.id)}<option value={r.id} translate="no">{r.label}</option>{/each}</select></label>
            <label class="grow">Channel<select bind:value={c.channel.index}>{#each privates(c.channel.radio) as ch (ch.index)}<option value={ch.index} translate="no">{ch.name || `Channel ${ch.index}`}</option>{:else}<option value={-1}>This radio has no private channel</option>{/each}</select></label></div>
        {/if}
        {#if sms}<label class="tick"><input type="checkbox" bind:checked={c.sms} /> Also by SMS, to each person's mobile number<Hint text="Also sends a text message through MeshFu's SMS radio (a cellular modem). Text messages leave the mesh and are not end-to-end encrypted." /></label>{/if}
        {#if v.automation}<label>Also notify outside<select bind:value={c.notify}><option value="">No</option>{#each v.addresses || [] as a (a.id)}<option value={a.id} translate="no">{a.name}</option>{/each}</select></label>{/if}
        <div class="row wrap"><button class="primary" onclick={saveCircles}>Save circles</button><button onclick={() => { circles = circlesNow(); editing = null }}>Cancel</button>
          <button class="danger" onclick={() => { if (confirm('Remove this circle? Geofences that use it are disabled.')) { circles = circles.filter((x) => x.id !== c.id); saveCircles() } }}>Remove</button></div>
      {:else}
        <div class="row wrap"><strong class="grow" translate="no">{c.name}</strong><button class="mini" onclick={() => (editing = c.id)}>Edit</button></div>
        <div class="small soft" translate="no">{c.members.map(contactName).join(', ')}</div>
        <div class="small soft">{c.channel ? 'One message on a private channel' : 'A direct message to each person\'s radio'}</div>
      {/if}
    </div>
  {:else}<p class="soft">No circles yet.</p>{/each}
  {#if !editing}<div><button class="primary" onclick={addCircle}>New circle</button></div>{/if}
</div>

<div class="card">
  <div class="row head wrap"><h3 class="grow">Which account is whom</h3>{#if links.length}<SortPick s={linkSort} />{/if}</div>
  <p class="small soft">Link each MeshFu account to its contact: its radio's position and answers then count as that person's, and it sees what concerns its circles.</p>
  {#each linkRows as l (l.k)}
    <div class="row wrap line2 fields"><input bind:value={l.account} placeholder="Account name" aria-label="Account name" maxlength="60" translate="no" />
      <select bind:value={l.contact} aria-label="Contact" class="grow"><option value="">Choose…</option>{#each v.contacts || [] as p (p.id)}<option value={p.id} translate="no">{p.name}</option>{/each}</select>
      <button class="mini danger" onclick={() => (links = links.filter((x) => x !== l))}>Remove</button></div>
  {/each}
  <div class="row wrap"><button onclick={() => links.push({ k: nextKey++, account: '', contact: '' })}>Add a link</button><button class="primary" onclick={saveLinks}>Save links</button></div>
</div>

<div class="card">
  <div class="row head wrap"><h3 class="grow">Geofences</h3>{#if fences.length}<SortPick s={fenceSort} />{/if}</div>
  {#if !v.automation}<p class="soft">Geofences use the areas of the Automation plugin. Enable Automation to use them.</p>
  {:else}
    <p class="small soft">Tell a circle when one of a circle's people enters or leaves an area. The areas are the Automation plugin's, shared with its rules.</p>
    {#each fenceRows as f (f.k)}
      <div class="line">
        <div class="row wrap"><label class="grow">Area<select bind:value={f.area}>{#each v.areas as a (a.id)}<option value={a.id} translate="no">{a.name}</option>{/each}</select></label>
          <label class="grow">When<select bind:value={f.when}><option value="both">Entering or leaving</option><option value="enter">Entering</option><option value="leave">Leaving</option></select></label></div>
        <div class="row wrap"><label class="grow">Whose<select bind:value={f.people}>{#each v.circles as c (c.id)}<option value={c.id} translate="no">{c.name}</option>{/each}</select></label>
          <label class="grow">Notify<select bind:value={f.tell}>{#each v.circles as c (c.id)}<option value={c.id} translate="no">{c.name}</option>{/each}</select></label></div>
        <div class="row wrap"><label class="tick grow"><input type="checkbox" bind:checked={f.on} /> Enabled</label><button class="mini danger" onclick={() => (fences = fences.filter((x) => x !== f))}>Remove</button></div>
      </div>
    {:else}<p class="soft">No geofences yet.</p>{/each}
    <div class="row wrap">{#if v.areas.length && v.circles.length}<button onclick={addFence}>Add a geofence</button>{/if}<button class="primary" onclick={() => put({ fences: fences.map(({ k, ...f }) => f) }, 'Geofences saved.')}>Save geofences</button></div>
    <form class="row wrap fields" onsubmit={addArea}>
      <input bind:value={area.name} placeholder="New area's name" maxlength="40" required aria-label="New area's name" />
      <input bind:value={area.where} placeholder="Latitude, longitude" required aria-label="Center: latitude, longitude" />
      <select bind:value={area.radius_m} aria-label="Radius" style="width:auto">{#each [100, 250, 500, 1000, 2000, 5000] as m}<option value={m}>{m >= 1000 ? `${m / 1000} km` : `${m} m`}</option>{/each}</select>
      <button type="button" onclick={hereArea}>This device's position</button><button class="primary">Add the area</button>
    </form>
  {/if}
</div>

<div class="card">
  <h3>Low battery warnings</h3>
  <p class="small soft">When the radio of someone in a circle falls to the chosen level, it is shown here and, if chosen, sent to their radio and to a circle. This happens once until the radio is charged again.</p>
  <label class="tick"><input type="checkbox" bind:checked={nudge.on} /> Warn about low batteries</label>
  <label>At or below<select bind:value={nudge.below}>{#each [10, 15, 20, 25, 30] as b}<option value={b}>{`${b}%`}</option>{/each}</select></label>
  <label class="tick"><input type="checkbox" bind:checked={nudge.self} /> Notify the person's radio<Hint text="Sends the reminder to the radio that is running low, so its owner sees it." /></label>
  <label>Also notify<select bind:value={nudge.circle}><option value="">Nobody else</option>{#each v.circles as c (c.id)}<option value={c.id} translate="no">{c.name}</option>{/each}</select></label>
  <div><button class="primary" onclick={() => put({ nudge }, 'Saved.')}>Save</button></div>
</div>

<div class="card">
  <h3>Monthly practice</h3>
  <p class="small soft">Once a month, a drill sweep asks a circle "Are you OK?", so that everyone knows how it works before it is needed. Everything a drill sends starts with DRILL.</p>
  <label class="tick"><input type="checkbox" bind:checked={practice.on} /> Monthly drill<Hint text="Once a month, a practice message marked DRILL goes to the circle, so everyone knows what to do before it is needed." /></label>
  <div class="row wrap"><label class="grow">Day of the month<select bind:value={practice.day}>{#each Array.from({ length: 28 }, (_, i) => i + 1) as d}<option value={d}>{d}</option>{/each}</select></label>
    <label class="grow">Time<input type="time" bind:value={practice.time} /></label></div>
  <label>Circle<select bind:value={practice.circle}><option value="">Choose…</option>{#each v.circles as c (c.id)}<option value={c.id} translate="no">{c.name}</option>{/each}</select></label>
  {#if v.next_practice}<p class="small soft">{`Next drill: ${stamp(v.next_practice)}.`}</p>{/if}
  <div><button class="primary" onclick={() => put({ practice }, 'Saved.')}>Save</button></div>
</div>

<div class="card">
  <h3>Answers by message</h3>
  <p class="small soft">During a sweep or a check-in, people answer by message: OK, HELP or PICK UP. At other times, such a message is acted on only when the option below is enabled, and only when it is short.</p>
  <label class="tick"><input type="checkbox" checked={v.setup.help_words} onchange={(e) => put({ help_words: e.currentTarget.checked })} /> Act on HELP and PICK UP at any time<Hint text="A message from a person's radio that says HELP or PICK UP is treated like pressing that button, even when no sweep or check-in is open." /></label>
  <label>Grace time for new check-ins<Hint text="How long after the time someone gave MeshFu waits before telling their circle that they have not checked in." /><select value={v.grace_min} onchange={(e) => put({ grace_min: +e.currentTarget.value })}>{#each [0, 15, 30, 60, 120] as m}<option value={m}>{m ? `${m} minutes` : 'None'}</option>{/each}</select></label>
</div>

<div class="card">
  <h3>Cabin and vehicle watch</h3>
  {#if !v.automation}<p class="soft">Cabin and vehicle watch makes rules in the Automation plugin. Enable Automation to use it.</p>
  {:else}
    <p class="small soft">Ready-made rules, made in the Automation plugin, where they can be changed or removed. Each shows an alert on the page, and if chosen also notifies outside or sends to a private channel.</p>
    <form class="form" onsubmit={addWatch}>
      <label>Watch for<select bind:value={watch.kind}>{#each WATCH as [k, t]}<option value={k}>{t}</option>{/each}</select></label>
      <label>{watch.kind === 'visitor' ? 'The radio at the cabin' : 'Receiving radio'}<select bind:value={watch.radio}>{#each v.radios || [] as r (r.id)}<option value={r.id} translate="no">{r.label}</option>{/each}</select></label>
      {#if watch.kind !== 'visitor'}
        <label>Node<select bind:value={watch.node} required><option value="">Choose…</option>{#each nodesOf(watch.radio) as n (n.id)}<option value={n.id} translate="no">{n.name}</option>{/each}</select></label>
        {#if watch.kind === 'vehicle'}<p class="small soft">Only nodes with a position are listed: the place it is parked now becomes an area.</p>{/if}
      {/if}
      <label>Name (optional)<input bind:value={watch.name} maxlength="40" placeholder={watch.kind === 'vehicle' ? 'for example: Truck' : watch.kind === 'freezer' ? 'for example: Cabin freezer' : 'for example: Cabin'} /></label>
      {#if watch.kind === 'vehicle'}<label>Moved farther than<select bind:value={watch.radius_m}>{#each [50, 100, 150, 300, 500, 1000] as m}<option value={m}>{`${m} m`}</option>{/each}</select></label>{/if}
      {#if watch.kind === 'freezer'}<label>Too warm above (°C)<input type="number" step="0.5" bind:value={watch.value} style="max-width:8em" /></label>
        <p class="small soft">This needs the Automation plugin's permission to read readings.</p>{/if}
      {#if watch.kind === 'door'}<label>Only messages containing (optional)<input bind:value={watch.contains} maxlength="80" placeholder="for example: open" /></label>{/if}
      <label>Also notify outside<select bind:value={watch.notify}><option value="">No</option>{#each v.addresses || [] as a (a.id)}<option value={a.id} translate="no">{a.name}</option>{/each}</select></label>
      <div class="row wrap"><label class="grow">Also send to<select bind:value={watch.chRadio}><option value="">No channel</option>{#each v.radios || [] as r (r.id)}<option value={r.id} translate="no">{r.label}</option>{/each}</select></label>
        {#if watch.chRadio}<label class="grow">Private channel<select bind:value={watch.chIndex}><option value={-1}>Choose…</option>{#each privates(watch.chRadio) as ch (ch.index)}<option value={ch.index} translate="no">{ch.name || `Channel ${ch.index}`}</option>{/each}</select></label>{/if}</div>
      <div class="row"><button class="primary">Create rules</button></div>
    </form>
  {/if}
</div>

<style>
  .pick { max-height: 14em; overflow-y: auto; border: 1px solid var(--line); border-radius: 6px; padding: 0.3em 0.5em; display: flex; flex-direction: column; gap: 0.2em; }
  .line2 { padding: 0.3em 0; border-bottom: 1px solid var(--line); }
  .mini { padding: 0.1em 0.6em; font-size: 0.85em; }
  .fields input { flex: 1 1 9em; min-width: 0; } .fields select { flex: 2 1 10em; min-width: 0; }
</style>
