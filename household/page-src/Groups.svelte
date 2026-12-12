<script lang="ts">
  // Weekend groups: a group for a trip or an event, joined with its QR code, with a meeting point and time everyone in
  // it sees, and its own private channel. It ends by itself, and is deleted some days after.
  import { untrack } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import { base, fromInput, here, localInput, tools } from './util'
  let { meshfu, v, reload }: { meshfu: any; v: any; reload: () => void } = $props()
  const { say, api, attempt, stamp } = untrack(() => tools(meshfu))
  const KEEP: Record<number, string> = { 0: 'At once', 1: 'After a day', 7: 'After a week', 30: 'After 30 days' }

  let form: any = $state(null), codes: any = $state({}), edit: any = $state(null), radio = $state(''), busy = $state(false)
  const list = sorter<any>('household-groups', {
    ends: { label: 'Ends', get: (g) => g.ends, kind: 'time' },
    name: { label: 'Name', get: (g) => g.name },
    members: { label: 'People', get: (g) => g.members.length, kind: 'number' },
    open: { label: 'Open', get: (g) => g.state === 'open', kind: 'flag' },
  }, 'ends', 'asc')

  function blank() {
    const now = Date.now() / 1000
    form = { name: '', ends: localInput(now + 2 * 86400), keep_days: 7, note: '', meet: { name: '', where: '', lat: null, lon: null, t: localInput(now + 3600) } }
  }
  const body = (f: any) => ({ ...f, ends: fromInput(f.ends), meet: { ...f.meet, t: fromInput(f.meet.t) } })
  async function make(e: Event) {
    e.preventDefault()
    if (await attempt(() => api('/api/household/groups', 'POST', body(form)))) { form = null; say('Group made. Show its code to the people coming.'); reload() }
  }
  async function save(e: Event) {
    e.preventDefault()
    if (await attempt(() => api(`/api/household/groups/${edit.id}`, 'PUT', body(edit)))) { edit = null; say('Saved.'); reload() }
  }
  function startEdit(g: any) { edit = { id: g.id, name: g.name, ends: localInput(g.ends), keep_days: g.keep_days, note: g.note, meet: { ...g.meet, t: localInput(g.meet.t) } } }
  async function spot(f: any) { const at = await here(); if (at) { f.meet.lat = at.lat; f.meet.lon = at.lon } else say('This device did not give a position.') }
  async function code(g: any, again = false) {
    if (again && !confirm('Make a new code? The old one stops working; people already in the group stay.')) return
    const out = await attempt(() => api(`/api/household/groups/${g.id}/code`, 'POST', { base_url: base(), new: again }))
    if (out) codes = { ...codes, [g.id]: out }
  }
  async function end(g: any) {
    if (!confirm(`End ${g.name} now? Its code stops working and its channel is retired.`)) return
    if (await attempt(() => api(`/api/household/groups/${g.id}/end`, 'POST'))) reload()
  }
  async function leave(g: any, account?: string) {
    if (await attempt(() => api(`/api/household/groups/${g.id}/leave`, 'POST', account ? { account } : {}))) reload()
  }
  async function setUp(g: any) {
    busy = true
    const out: any = await attempt(() => api(`/api/household/groups/${g.id}/radio`, 'POST', { radio }))
    busy = false
    if (out) { say(`Done on ${out.radio}: channel ${out.channel} in slot ${out.slot}. It is taken off again when the group ends.`); reload() }
  }
</script>

<div class="card">
  <div class="row wrap"><h3 class="grow">Weekend groups</h3>{#if !form}<button class="primary" onclick={blank}>New group</button>{/if}</div>
  <p>A group for a trip or an event: people join by scanning its code, everyone sees the meeting point and time, and it has its own private channel. It ends by itself, and is deleted afterwards.</p>
  {#if form}
    <form class="form" onsubmit={make}>
      <label>Name<input bind:value={form.name} maxlength="60" placeholder="for example: Ski weekend" required translate="no" /></label>
      <label>Ends<input type="datetime-local" bind:value={form.ends} required /></label>
      <label>Meeting point<input bind:value={form.meet.name} maxlength="80" placeholder="for example: Base lodge" translate="no" /></label>
      <label>How to find it<input bind:value={form.meet.where} maxlength="200" translate="no" /></label>
      <div class="row wrap"><label class="grow">Meet at<input type="datetime-local" bind:value={form.meet.t} /></label><button type="button" onclick={() => spot(form)}>I am there now: use this position</button></div>
      {#if form.meet.lat != null}<p class="small soft" translate="no">{form.meet.lat.toFixed(5)}, {form.meet.lon.toFixed(5)}</p>{/if}
      <label>Note<input bind:value={form.note} maxlength="300" translate="no" /></label>
      <label>Delete it after it ends<select bind:value={form.keep_days}>{#each v.keep_days as d (d)}<option value={d}>{KEEP[d]}</option>{/each}</select></label>
      <div class="row wrap"><button class="primary">Make the group</button><button type="button" onclick={() => (form = null)}>Cancel</button></div>
    </form>
  {/if}
</div>

{#if v.groups.length > 1}<SortPick s={list} />{/if}
{#each list.sort(v.groups) as g (g.id)}
  <div class="card" class:over={g.state !== 'open'}>
    <div class="row wrap"><h3 class="grow" translate="no">{g.name}</h3><span class="small soft">{g.state === 'open' ? `Ends ${stamp(g.ends)}` : `Ended. Deleted ${stamp(g.removed_at)}`}</span></div>
    {#if edit?.id === g.id}
      <form class="form" onsubmit={save}>
        <label>Name<input bind:value={edit.name} maxlength="60" required translate="no" /></label>
        <label>Ends<input type="datetime-local" bind:value={edit.ends} required /></label>
        <label>Meeting point<input bind:value={edit.meet.name} maxlength="80" translate="no" /></label>
        <label>How to find it<input bind:value={edit.meet.where} maxlength="200" translate="no" /></label>
        <div class="row wrap"><label class="grow">Meet at<input type="datetime-local" bind:value={edit.meet.t} /></label><button type="button" onclick={() => spot(edit)}>I am there now: use this position</button></div>
        <label>Note<input bind:value={edit.note} maxlength="300" translate="no" /></label>
        <label>Delete it after it ends<select bind:value={edit.keep_days}>{#each v.keep_days as d (d)}<option value={d}>{KEEP[d]}</option>{/each}</select></label>
        <div class="row wrap"><button class="primary">Save</button><button type="button" onclick={() => (edit = null)}>Cancel</button></div>
      </form>
    {:else}
      {#if g.meet.name || g.meet.where || g.meet.t}
        <div class="meet"><b>Meet:</b> <span translate="no">{[g.meet.name, g.meet.where].filter(Boolean).join(', ')}</span>{#if g.meet.t}{' · '}{stamp(g.meet.t)}{/if}
          {#if g.meet.lat != null}{' '}<button class="link" onclick={() => meshfu.map.focus({ lat: g.meet.lat, lon: g.meet.lon, name: g.meet.name || g.name })}>Show on the map</button>{/if}</div>
      {/if}
      {#if g.note}<p translate="no">{g.note}</p>{/if}
      <div class="small soft">{g.members.length === 1 ? '1 person:' : `${g.members.length} people:`} <span translate="no">{g.members.join(', ')}</span></div>
    {/if}
    {#if g.state === 'open'}
      {#if codes[g.id]}
        <div class="qrs"><figure>{@html codes[g.id].qr}<figcaption>Scan with the phone's camera to join in MeshFu.</figcaption></figure>
          {#if codes[g.id].channel?.meshtastic_qr}<figure>{@html codes[g.id].channel.meshtastic_qr}<figcaption>Scan in the Meshtastic app for the group's channel.</figcaption></figure>{/if}
          {#if codes[g.id].channel?.meshcore_qr}<figure>{@html codes[g.id].channel.meshcore_qr}<figcaption>Or in the MeshCore app.</figcaption></figure>{/if}</div>
        <input readonly value={codes[g.id].url} aria-label="Link" onfocus={(x) => x.currentTarget.select()} />
      {/if}
      <div class="row wrap">
        <button onclick={() => (codes[g.id] ? (codes = { ...codes, [g.id]: null }) : code(g))}>{codes[g.id] ? 'Hide the code' : 'Show the code to join'}</button>
        {#if g.mine}<button onclick={() => startEdit(g)}>Change</button><button onclick={() => code(g, true)}>New code</button><button class="danger" onclick={() => end(g)}>End now</button>
        {:else}<button onclick={() => leave(g)}>Leave</button>{/if}
      </div>
      {#if g.mine && v.radios.length}
        <div class="row wrap"><label class="grow">Put its channel on a radio here<select bind:value={radio}><option value="">Choose a radio</option>{#each v.radios as r (r.id)}<option value={r.id} disabled={r.state !== 'connected'} translate="no">{r.label}</option>{/each}</select></label>
          <button disabled={!radio || busy} onclick={() => setUp(g)}>Set up</button></div>
      {/if}
    {/if}
  </div>
{:else}
  <p class="soft">No groups yet.</p>
{/each}
