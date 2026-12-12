<script lang="ts">
  // Our street: the households of a block or a neighborhood, each showing only what it chose to share, and how each is
  // after an event. Seen only by the accounts of its households (and administrators); nothing of it leaves this server.
  import { untrack } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import { NEED, OFFER, STATUS, WHERE, base, here, tools } from './util'
  let { meshfu, v, reload, code = '' }: { meshfu: any; v: any; reload: () => void; code?: string } = $props()
  const { say, api, attempt, stamp } = untrack(() => tools(meshfu))
  const RANK: Record<string, number> = { help: 0, unknown: 1, ok: 2 }

  let newName = $state(''), joinCode = $state(untrack(() => code)), joinHouse = $state(''), shown: any = $state({}), tell = $state(false), edit: any = $state({}), pick: any = $state({})
  $effect(() => { if (!joinHouse && v.households.length) joinHouse = v.households[0].id })
  const list = sorter<any>('household-street', {
    status: { label: 'How they are', get: (r) => RANK[r.status.state], kind: 'order' },
    name: { label: 'Household', get: (r) => r.name },
    offers: { label: 'Can offer', get: (r) => r.offers.length },
    needs: { label: 'Might need', get: (r) => r.needs.length },
    heard: { label: 'Last told', get: (r) => r.status.t, kind: 'time' },
  }, 'status')

  async function start(e: Event) {
    e.preventDefault()
    if (await attempt(() => api('/api/household/streets', 'POST', { name: newName }))) { newName = ''; reload() }
  }
  async function join(e: Event) {
    e.preventDefault()
    const c = joinCode.trim().replace(/^.*[?&]join=([^#&]+).*$/, '$1')
    if (await attempt(() => api('/api/household/streets/join', 'POST', { code: c, household: joinHouse }))) { joinCode = ''; say('Your household is in the street.'); reload() }
  }
  async function showCode(s: any, again = false) {
    if (again && !confirm('Make a new code? The old one stops working; households already in the street stay.')) return
    const out = await attempt(() => api(`/api/household/streets/${s.id}/code`, 'POST', { base_url: base(), new: again }))
    if (out) shown = { ...shown, [s.id]: out }
  }
  // our household in this street (an account in several households of one street chooses which)
  const ours = (s: any) => s.households.filter((r: any) => r.mine)
  function entry(s: any) { return ours(s).find((r: any) => r.id === pick[s.id]) || ours(s)[0] }
  $effect(() => {                                         // a draft of what each of our households shares, per street
    for (const s of v.streets) {
      const e = entry(s)
      if (e && untrack(() => edit[s.id]?.hid) !== e.id) edit[s.id] = { hid: e.id, offers: [...e.offers], offers_text: e.offers_text, needs: [...e.needs], needs_text: e.needs_text, share: { ...e.share } }
    }
  })
  async function saveShare(s: any) {
    const e = entry(s)
    const { hid, ...body } = edit[s.id]
    if (await attempt(() => api(`/api/household/streets/${s.id}/${e.id}`, 'PUT', body))) { say('Saved.'); delete edit[s.id]; reload() }
  }
  async function status(s: any, state: string) {
    const e = entry(s)
    const pos = tell ? await here(5000) : null
    const out: any = await attempt(() => api(`/api/household/streets/${s.id}/${e.id}`, 'PUT', { status: state, tell, ...(pos || {}) }))
    if (out) { say(state === 'ok' ? 'Your street sees that you are OK.' : state === 'help' ? 'Your street sees that you need help.' : 'Saved.'); if (tell && !out.told) say('Your circle could not be told: is Safety on?'); reload() }
  }
  function toMap(s: any) {
    const pts = s.households.filter((r: any) => r.lat != null)
    if (!pts.length) return say('No household in this street shows where it is.')
    meshfu.map.layer('street', {
      data: { type: 'FeatureCollection', features: pts.map((r: any) => ({ type: 'Feature', geometry: { type: 'Point', coordinates: [r.lon, r.lat] },
        properties: { name: r.name, state: r.status.state } })) },
      style: { type: 'circle', paint: { 'circle-radius': 8, 'circle-stroke-width': 2, 'circle-stroke-color': '#fff',
        'circle-color': ['match', ['get', 'state'], 'help', '#c0392b', 'ok', '#27ae60', '#7f8c8d'] } },
    })
    meshfu.map.focus({ lat: pts[0].lat, lon: pts[0].lon, name: s.name })
  }
  async function leave(s: any) {
    const e = entry(s)
    if (e && confirm(`Take your household out of ${s.name}?`) && (await attempt(() => api(`/api/household/streets/${s.id}/${e.id}`, 'DELETE')))) reload()
  }
  async function remove(s: any) {
    if (confirm(`Remove ${s.name} for every household in it?`) && (await attempt(() => api(`/api/household/streets/${s.id}`, 'DELETE')))) { meshfu.map.remove('street'); reload() }
  }
  const tick = (arr: string[], k: string, on: boolean) => (on ? [...arr.filter((x) => x !== k), k] : arr.filter((x) => x !== k))
</script>

<div class="card">
  <h3>Our street</h3>
  <p>For a block or a neighborhood: the households that joined, what each can offer (a nurse, a generator, water) and might need (oxygen, help moving), and after an event, who is OK. Each household chooses exactly what it shares. Only the street's households see it, and it never leaves this server.</p>
  {#if !v.households.length}<p class="soft">Start your household's plan first: a street is made of households.</p>{/if}
</div>

{#each v.streets as s (s.id)}
  {@const mine = entry(s)}
  <div class="card">
    <div class="row wrap"><h3 class="grow" translate="no">{s.name}</h3><span class="small">{`OK: ${s.ok}`}{' · '}<span class:bad={s.help > 0}>{`Need help: ${s.help}`}</span></span></div>
    {#if ours(s).length > 1}<label>Our household<select bind:value={pick[s.id]}>{#each ours(s) as r (r.id)}<option value={r.id} translate="no">{r.name}</option>{/each}</select></label>{/if}
    {#if mine}
      <div class="three">
        <button class="big ok" onclick={() => status(s, 'ok')}>We are OK</button>
        <button class="big help" onclick={() => status(s, 'help')}>We need help</button>
        <button class="big" onclick={() => status(s, 'unknown')}>Clear</button>
      </div>
      {#if v.safety}<label class="tick"><input type="checkbox" bind:checked={tell} /> Also tell my circle (Safety), with this device's position</label>{/if}
    {/if}
    <div class="row wrap"><SortPick s={list} /><button onclick={() => toMap(s)}>Show on the map</button></div>
    {#each list.sort(s.households) as r (r.id)}
      <div class="line">
        <div class="row wrap"><b class="grow"><span translate="no">{r.name}</span>{#if r.mine}{' '}<span class="small soft">(yours)</span>{/if}</b>
          <span class:bad={r.status.state === 'help'} class:okc={r.status.state === 'ok'}>{STATUS[r.status.state]}</span>
          {#if r.status.t}<span class="small soft">{stamp(r.status.t)}</span>{/if}</div>
        {#if r.offers.length || r.offers_text}<div class="small items"><span>Can offer:</span>{#each r.offers as o (o)}<span class="item">{OFFER[o]}</span>{/each}{#if r.offers_text}<span class="item" translate="no">{r.offers_text}</span>{/if}</div>{/if}
        {#if r.needs.length || r.needs_text}<div class="small items"><span>Might need:</span>{#each r.needs as o (o)}<span class="item">{NEED[o]}</span>{/each}{#if r.needs_text}<span class="item" translate="no">{r.needs_text}</span>{/if}</div>{/if}
        <div class="small soft">{r.people === 1 ? '1 person' : `${r.people} people`}{#if r.phone}{' · '}<span translate="no">{r.phone}</span>{/if}{#if r.lat != null}{' · '}{r.rough ? 'roughly placed' : 'placed'}{' '}<button class="link" onclick={() => meshfu.map.focus({ lat: r.lat, lon: r.lon, name: r.name })}>Show</button>{/if}</div>
      </div>
    {/each}

    {#if mine && edit[s.id]}
      {@const e = edit[s.id]}
      <details>
        <summary>What our household shares</summary>
        <div class="form">
          <b>We can offer</b>
          <div class="ticks">{#each Object.entries(OFFER) as [k, label] (k)}<label class="tick"><input type="checkbox" checked={e.offers.includes(k)} onchange={(x) => (e.offers = tick(e.offers, k, x.currentTarget.checked))} /> {label}</label>{/each}</div>
          <input bind:value={e.offers_text} maxlength="200" placeholder="Anything else we can offer" aria-label="Anything else we can offer" translate="no" />
          <b>We might need</b>
          <div class="ticks">{#each Object.entries(NEED) as [k, label] (k)}<label class="tick"><input type="checkbox" checked={e.needs.includes(k)} onchange={(x) => (e.needs = tick(e.needs, k, x.currentTarget.checked))} /> {label}</label>{/each}</div>
          <input bind:value={e.needs_text} maxlength="200" placeholder="Anything else we might need" aria-label="Anything else we might need" translate="no" />
          <b>Who sees what</b>
          <label class="tick"><input type="checkbox" bind:checked={e.share.offers} /> Show what we can offer</label>
          <label class="tick"><input type="checkbox" bind:checked={e.share.needs} /> Show what we might need</label>
          <label class="tick"><input type="checkbox" bind:checked={e.share.phone} /> Show our home phone</label>
          <label>Where we live<select bind:value={e.share.where}>{#each Object.entries(WHERE) as [k, label] (k)}<option value={k}>{label}</option>{/each}</select></label>
          <p class="small soft">Where you live comes from the position in your family plan. Your own household always sees everything here.</p>
          <div><button class="primary" onclick={() => saveShare(s)}>Save</button></div>
        </div>
      </details>
    {/if}

    <details>
      <summary>Invite neighbors</summary>
      {#if shown[s.id]}<div class="qrs"><figure>{@html shown[s.id].qr}<figcaption>A neighbor scans this with their phone, or opens the link, and adds their household.</figcaption></figure></div>
        <input readonly value={shown[s.id].url} aria-label="Link" onfocus={(x) => x.currentTarget.select()} />
      {:else}<button onclick={() => showCode(s)}>Show the street's code</button>{/if}
      {#if s.mine}<button onclick={() => showCode(s, true)}>Make a new code</button>{/if}
    </details>
    <div class="row wrap">{#if mine}<button onclick={() => leave(s)}>Leave this street</button>{/if}{#if s.mine || v.me.role === 'admin'}<button class="danger" onclick={() => remove(s)}>Remove the street</button>{/if}</div>
  </div>
{/each}

{#if v.households.length}
  <div class="card">
    <h3>Join a street</h3>
    <form class="form" onsubmit={join}>
      <label>The street's code or link<input bind:value={joinCode} required autocomplete="off" /></label>
      {#if v.households.length > 1}<label>Which household<select bind:value={joinHouse}>{#each v.households as h (h.id)}<option value={h.id} translate="no">{h.name}</option>{/each}</select></label>{/if}
      <div><button class="primary">Join</button></div>
    </form>
    <h3>Start a street</h3>
    <form class="row wrap" onsubmit={start}><input class="grow" bind:value={newName} maxlength="60" placeholder="for example: Elm Street" aria-label="Street or neighborhood" required /><button>Start</button></form>
  </div>
{/if}
