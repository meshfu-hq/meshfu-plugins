<script lang="ts">
  // The "Contacts beyond the mesh" plugin's pane: the people who are not on TAK and are shown to the TAK devices as
  // contacts, what happened with each, and (for administrators) adding, changing and removing them.
  // (it reaches MeshFu only through `meshfu`, the page interface, version 2)
  import { onMount, onDestroy, tick as settled, untrack } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const say = (t: string) => meshfu.say(t)
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  const isAdmin = untrack(() => meshfu.me().role === 'admin')      // who is signed in does not change while the pane is open
  const ago = (t: number | null) => (t ? (meshfu.format?.ago ? meshfu.format.ago(t) : new Date(t * 1000).toLocaleString()) : '')
  const HAND = '\u0000'                                      // "enter it by hand" in the list of people
  let v = $state<any>(null), radios = $state<any[]>([]), nodesAllowed = $state(true), form = $state<any>(null), busy = $state(false), removing = $state(''), beat = $state(0)
  let formEl = $state<HTMLDivElement>()
  let timer: ReturnType<typeof setInterval>, wait: ReturnType<typeof setTimeout>

  const KIND: Record<string, string> = { mesh: 'Mesh node', sms: 'SMS', email: 'Email', satellite: 'Satellite' }
  // who else can read what goes to a contact, by the kind of radio it is on
  const PRIVACY: Record<string, string> = {
    mesh: 'A direct message on the mesh, for that node alone.',
    unknown: 'A direct message on this radio: how private it is depends on the radio.',
    key: "Goes through an MQTT server, where anyone with the channel's key can read it.",
    clear: 'Sent in the clear by radio: anyone listening can read it.',
    sms: 'Leaves the mesh as SMS over the phone network and is not end-to-end encrypted.',
    email: 'Leaves the mesh as email over the internet and is not end-to-end encrypted.',
    satellite: "Leaves the mesh by satellite through the service's gateway and is not end-to-end encrypted.",
  }
  const PERSON: Record<string, string> = { mesh: 'Node', sms: 'Phone number', email: 'Email address', satellite: 'Gateway' }
  const EXAMPLE: Record<string, string> = { mesh: 'Node ID', sms: '+15550100', email: 'name@example.org' }

  async function load() { const out = await attempt(() => api('/api/tak-contacts')); if (out) v = out }
  async function loadChoices() {
    if (!isAdmin) return
    const out: any = await api('/api/tak-contacts/choices').catch(() => null)
    if (out) { radios = out.radios || []; nodesAllowed = !!out.nodes }
  }
  let off: any, offGranted: any                              // taken away when the pane closes
  onMount(() => {
    if (typeof meshfu.on === 'function') {
      off = meshfu.on('changed', () => { clearTimeout(wait); wait = setTimeout(() => load(), 400) })
      offGranted = meshfu.on('granted', () => { load(); loadChoices() })
    }
    load(); loadChoices()
    timer = setInterval(() => { if (document.visibilityState === 'visible') { beat++; load() } }, 30000)
  })
  onDestroy(() => { clearInterval(timer); clearTimeout(wait); if (typeof off === 'function') off(); if (typeof offGranted === 'function') offGranted() })

  // ---- the switches
  async function setOn(on: boolean) {
    busy = true
    const out = await attempt(() => api('/api/tak-contacts', 'PUT', { on }))
    busy = false
    if (out) { v = out; say(on ? 'Contacts are enabled.' : 'Contacts are disabled.') } else load()
  }
  async function setContact(r: any, on: boolean) {
    busy = true
    const out = await attempt(() => api('/api/tak-contacts/contacts/' + r.id, 'PUT', { on }))
    busy = false
    if (out) v = out; else load()
  }

  // ---- adding, changing, removing
  const usable = $derived(radios.filter((r) => r.way && !(r.way === 'gateway' && r.taken)))
  const radio = $derived(form ? radios.find((r) => r.id === form.radio) : null)
  const peers = $derived(((radio?.peers || []) as any[]).filter((p) => !p.taken))
  const byHand = $derived(!!form && !form.id && radio?.way === 'direct' && (form.pick === HAND || !peers.length))
  async function show() { await settled(); formEl?.scrollIntoView({ block: 'nearest' }) }
  function openAdd() {
    removing = ''
    form = { id: '', name: '', radio: usable[0]?.id || '', pick: '', peer: '', to: 'writer', daily: v.limits.daily_default, on: true }
    loadChoices(); show()
  }
  function openEdit(r: any) {
    removing = ''
    form = { id: r.id, name: r.name, was: r.name, kind: r.kind, privacy: r.privacy, radio_label: r.radio_label, peer: r.peer || '', to: r.to, daily: r.daily, on: r.on }
    show()
  }
  function pickRadio(id: string) { form.radio = id; form.pick = ''; form.peer = '' }
  function pickPeer(id: string) {
    form.pick = id
    const p = peers.find((x) => x.id === id)
    if (p && p.name && !form.name.trim() && p.name !== p.id) form.name = p.name.slice(0, v.limits.name)      // a node's own name is a start
  }
  async function save() {
    const f = form
    const body: any = { name: f.name, to: f.to, daily: Number(f.daily), on: !!f.on }
    if (!f.id) { body.radio = f.radio; body.peer = radio?.way === 'gateway' ? '' : byHand ? f.peer : f.pick }
    busy = true
    const out = await attempt(() => (f.id ? api('/api/tak-contacts/contacts/' + f.id, 'PUT', body) : api('/api/tak-contacts/contacts', 'POST', body)))
    busy = false
    if (!out) return
    v = out; form = null
    say(f.id ? 'Saved.' : 'Contact added.')
    loadChoices()
  }
  async function remove(r: any) {
    busy = true
    const out = await attempt(() => api('/api/tak-contacts/contacts/' + r.id, 'DELETE'))
    busy = false; removing = ''
    if (out) { v = out; if (form?.id === r.id) form = null; say('Contact removed.'); loadChoices() } else load()
  }

  // ---- what the list says
  const answersTo = (r: any) => (r.to === 'everyone' ? 'Everyone connected' : r.writer || 'Nobody yet')
  const stateOf = (r: any) => r.problem ? r.problem : !v?.conf.on || !r.on ? 'Not shown' : !r.shown ? 'Not shown yet' : r.place === 'node' ? "Shown at its node's position" : 'Shown without a position'
  const cols: Record<string, any> = {
    name: { label: 'Name', get: (r: any) => r.name },
    kind: { label: 'Kind', get: (r: any) => KIND[r.kind] || r.kind },
    radio: { label: 'Radio', get: (r: any) => r.radio_label },
    ...(isAdmin ? { peer: { label: 'Address', get: (r: any) => r.peer } } : {}),
    heard: { label: 'Last heard', get: (r: any) => r.heard, kind: 'time' },
    written: { label: 'Last sent', get: (r: any) => r.written, kind: 'time' },
    sent: { label: 'Sent today', get: (r: any) => r.sent_today, kind: 'number' },
    to: { label: 'Answers go to', get: answersTo },
    on: { label: 'Enabled', get: (r: any) => r.on, kind: 'flag' },
    state: { label: 'On TAK devices', get: stateOf },
  }
  const list = sorter<any>('tak-contacts', cols, 'name')
  const rows = $derived(list.sort(v?.contacts || []))
  const shownCount = $derived((v?.contacts || []).filter((r: any) => r.shown).length)
</script>

<div class="page">
  <h2>Contacts beyond the mesh</h2>
  <p class="small soft lead">Puts people who are not on TAK into the contact lists of the TAK devices connected to this server: a mesh node, a phone reached by SMS, an email address. A TAK user writes to one like to any other contact, and the answer comes back into that chat.</p>
  {#if !v}<p class="soft">Loading…</p>
  {:else}
    {#if v.dark}<p class="note">MeshFu is dark: nothing is sent.</p>{/if}
    {#if v.missing?.length}<div class="card warn small"><strong>Some permissions are missing.</strong>{#each v.missing as m (m)} <span>{m}</span>{/each} <span>An administrator allows them in the Plugin manager (Contacts beyond the mesh, Permissions…).</span>{#if isAdmin && meshfu.open} <button onclick={() => meshfu.open({ permissions: true })}>Open permissions</button>{/if}</div>{/if}
    {#if v.note}<p class="note small">{v.note}</p>{/if}

    {#if form}
      <div class="card" bind:this={formEl}>
        <h3>{form.id ? `Change ${form.was}` : 'Add a contact'}</h3>
        <div class="grid">
          <label>Name
            <input bind:value={form.name} maxlength={v.limits.name} placeholder="Name in the TAK contact list" /></label>
          {#if form.id}
            <div class="fixed"><span class="soft small">Reached by</span><span>{KIND[form.kind] || form.kind}</span><span class="small soft" translate="no">{form.peer ? `${form.radio_label} · ${form.peer}` : form.radio_label}</span></div>
          {:else}
            <label>Radio
              <select value={form.radio} onchange={(e) => pickRadio(e.currentTarget.value)}>
                {#if !usable.length}<option value="">No radio can send direct messages now</option>{/if}
                {#each usable as r (r.id)}<option value={r.id}>{r.label}</option>{/each}
              </select></label>
            {#if radio?.way === 'direct'}
              {#if peers.length}
                <label>{PERSON[radio.kind] || 'Node'}
                  <select value={form.pick} onchange={(e) => pickPeer(e.currentTarget.value)}>
                    <option value="">Choose from the list</option>
                    {#each peers as p (p.id)}<option value={p.id} translate="no">{p.name && p.name !== p.id ? `${p.name} · ${p.id}` : p.id}</option>{/each}
                    <option value={HAND}>Enter it by hand…</option>
                  </select></label>
              {/if}
              {#if byHand}
                <label>{peers.length ? 'Entered by hand' : PERSON[radio.kind] || 'Node'}
                  <input bind:value={form.peer} placeholder={EXAMPLE[radio.kind] || 'Node ID'} autocapitalize="off" autocomplete="off" spellcheck="false" /></label>
              {/if}
            {/if}
          {/if}
          <label>Answers go to
            <select bind:value={form.to}>
              <option value="writer">The TAK device that wrote last</option>
              <option value="everyone">Everyone connected</option>
            </select></label>
          <label>Messages a day
            <input type="number" min={v.limits.daily[0]} max={v.limits.daily[1]} step="1" bind:value={form.daily} /></label>
        </div>
        {#if !form.id}
          {#if radio?.way === 'gateway'}<p class="small soft">A satellite modem has one conversation, with its gateway, which passes messages on as the satellite account is set up. The contact is that gateway.</p>{/if}
          {#if radio?.way === 'direct' && !nodesAllowed}<p class="small soft">This plugin is not allowed to read the node list, so there is nothing to choose from: enter the node ID, phone number or address.</p>{/if}
          {#if radio}<p class="small soft">{`One message on this radio carries up to ${radio.room} bytes: a longer line is cut.`}</p>{/if}
          {#if radios.length > usable.length}<p class="small soft">Not listed: radios that are off, that only receive, or that have no direct messages.</p>{/if}
        {/if}
        {#if radio || form.id}<p class="note small">{PRIVACY[form.id ? form.privacy : radio.privacy] || PRIVACY.unknown}</p>{/if}
        {#if form.to === 'everyone'}<p class="small soft">Everything this person sends is then shown on every connected TAK device, whoever wrote.</p>{/if}
        <label class="tick"><input type="checkbox" bind:checked={form.on} /> <span>Enable this contact</span></label>
        <div class="row wrap" style="margin-top:0.6em">
          <button class="primary" onclick={save} disabled={busy || (!form.id && !radio)}>{form.id ? 'Save' : 'Add contact'}</button>
          <button onclick={() => (form = null)} disabled={busy}>Cancel</button>
        </div>
      </div>
    {/if}

    <div class="card">
      <div class="row wrap">
        <h3 class="grow" style="margin:0">{`Contacts (${v.contacts.length} of ${v.limits.most})`}</h3>
        {#if isAdmin && !form}<button class="primary" onclick={openAdd} disabled={busy || v.contacts.length >= v.limits.most}>Add a contact</button>{/if}
      </div>
      {#if isAdmin}<label class="tick switch"><input type="checkbox" checked={v.conf.on} disabled={busy} onchange={(e) => setOn(e.currentTarget.checked)} /> <span>Enable contacts on the TAK devices</span></label>
      {:else}<p class="small soft">{v.conf.on ? 'Contacts are enabled. Only administrators change them.' : 'Contacts are disabled. Only administrators change them.'}</p>{/if}
      <p class="small soft">{#if !v.conf.on}<span>While this is disabled, no contact is on the TAK devices and nothing is sent.</span>
        {:else}<span>{shownCount === 1 ? "1 contact is in the TAK devices' contact lists." : `${shownCount} contacts are in the TAK devices' contact lists.`}</span> <span>{v.devices === 0 ? 'No TAK device is connected to this server.' : v.devices === 1 ? '1 TAK device is connected.' : `${v.devices} TAK devices are connected.`}</span>{/if}</p>
      {#if v.contacts.length}
        <!-- each contact a block of its own, with every column named: ten columns do not fit a pane side by side. The
             Sort menu offers every one of them, both ways -->
        <div class="sortrow"><SortPick s={list} /></div>
        <div class="list">{#key beat}{#each rows as r (r.id)}
          <div class="item" class:offrow={!r.on || !v.conf.on}>
            <div class="row wrap head">
              <strong class="grow name" translate="no">{r.name}</strong>
              {#if isAdmin}
                {#if removing === r.id}<span class="small">Remove this contact?</span><button class="danger" onclick={() => remove(r)} disabled={busy}>Remove</button><button onclick={() => (removing = '')}>Cancel</button>
                {:else}<label class="tick"><input type="checkbox" checked={r.on} disabled={busy} onchange={(e) => setContact(r, e.currentTarget.checked)} /> <span>Enabled</span></label><button onclick={() => openEdit(r)} disabled={busy}>Change</button><button onclick={() => (removing = r.id)} disabled={busy}>Remove…</button>{/if}
              {/if}
            </div>
            <div class="fields small">
              <div class="f wide"><span class="lab">Kind</span><span class="val"><span>{KIND[r.kind] || r.kind}</span><span class="under soft">{PRIVACY[r.privacy] || PRIVACY.unknown}</span></span></div>
              <div class="f"><span class="lab">Radio</span><span class="val" translate="no">{r.radio_label}</span></div>
              {#if isAdmin}<div class="f"><span class="lab">Address</span><span class="val" translate="no">{r.peer || '—'}</span></div>{/if}
              <div class="f"><span class="lab">Last heard</span><span class="val">{r.heard ? ago(r.heard) : '—'}</span></div>
              <div class="f"><span class="lab">Last sent</span><span class="val">{r.written ? ago(r.written) : '—'}</span></div>
              <div class="f"><span class="lab">Sent today</span><span class="val" translate="no">{`${r.sent_today} / ${r.daily}`}</span></div>
              {#if !isAdmin}<div class="f"><span class="lab">Enabled</span><span class="val">{r.on ? 'Yes' : 'No'}</span></div>{/if}
              <div class="f wide"><span class="lab">Answers go to</span><span class="val">{#if r.to === 'everyone'}<span>Everyone connected</span>{:else if r.writer}<span translate="no">{r.writer}</span><span class="under soft">{`Wrote last, ${ago(r.writer_t)}.`}</span>{:else}<span>Nobody yet</span><span class="under soft">No TAK device wrote to this contact in the last 24 hours.</span>{/if}
                {#if r.waiting}<span class="under">{r.waiting === 1 ? '1 answer is waiting for that device to connect.' : `${r.waiting} answers are waiting for that device to connect.`}</span>{/if}
                {#if r.missed}<span class="under">{r.missed === 1 ? '1 answer went to no TAK device.' : `${r.missed} answers went to no TAK device.`}</span>{/if}</span></div>
              <div class="f wide"><span class="lab">On TAK devices</span><span class="val" class:bad={!!r.problem} class:yes={!r.problem && r.shown}>{stateOf(r)}</span></div>
            </div>
          </div>
        {/each}{/key}</div>
      {:else}<p class="soft">{isAdmin ? 'No contacts yet. Add the first one with “Add a contact”.' : 'No contacts yet. An administrator adds them.'}</p>{/if}
      {#if !isAdmin && v.contacts.length}<p class="small soft">Phone numbers and addresses are shown to administrators only.</p>{/if}
      {#if v.refused}<p class="small soft">{v.refused === 1 ? '1 line was not sent since MeshFu started, and its writer was told why.' : `${v.refused} lines were not sent since MeshFu started, and their writers were told why.`}</p>{/if}
    </div>

    <div class="card">
      <h3>How it works</h3>
      <ul class="small">
        <li>A line a TAK user writes to a contact goes to that person alone, as “callsign: words”, cut to what the radio carries.</li>
        <li>Lines to All Chat Rooms or to a group are never sent out, and neither are markers or files.</li>
        <li>{`At most one message every ${v.limits.gap_s} seconds goes to a contact, and no more in a day than the number set for it. The day starts at midnight, server time.`}</li>
        <li>SMS, email and satellite messages cost money, and they leave the mesh: they are not end-to-end encrypted.</li>
        <li>When a line is not sent, its writer is told why by a chat line from the server.</li>
        <li>{`An answer goes to the TAK device that last wrote to that contact, if that was within the last ${v.limits.writer_hours} hours. If that device is not connected, a few answers wait for it.`}</li>
        <li>Every message from that person counts as an answer, even one that answers something written in MeshFu's Inbox.</li>
        <li>An answer that goes to no TAK device is still in MeshFu's Inbox, in the conversation with that person.</li>
        <li>A contact that is a mesh node is shown at the node's last reported position, if this plugin may read nodes and their positions.</li>
        <li>Every other contact has no position. TAK needs one for each contact, so it is given latitude 0, longitude 0, which TAK uses for an unknown position.</li>
        <li>Nothing is sent while MeshFu is dark.</li>
      </ul>
    </div>
  {/if}
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; min-width: 0; max-width: 76em; } .wrap { flex-wrap: wrap; }
  .lead { margin: 0; }
  h3 { margin-top: 0; }
  .warn { border-color: var(--bad); }
  .bad { color: var(--bad); } .yes { color: var(--ok); }
  .note { margin: 0.3em 0; padding: 0.4em 0.6em; border-left: 3px solid var(--accent); background: var(--bg); color: var(--ink); }
  .tick { display: inline-flex; gap: 0.35em; align-items: center; margin: 0.5em 0 0; color: var(--ink); font-size: 1em; } .tick input { width: auto; margin: 0; }
  .switch { display: flex; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 15em), 1fr)); gap: 0.6em 1em; margin-bottom: 0.4em; }
  .grid label { display: flex; flex-direction: column; margin: 0; min-width: 0; } .grid select, .grid input { width: 100%; min-width: 0; margin-top: 0.2em; }
  .fixed { display: flex; flex-direction: column; min-width: 0; overflow-wrap: anywhere; }
  select, input { max-width: 100%; }
  ul { margin: 0; padding-left: 1.2em; } li { margin: 0.25em 0; overflow-wrap: anywhere; }
  .sortrow { margin-top: 0.6em; }
  .list { display: flex; flex-direction: column; margin-top: 0.5em; }
  .item { padding: 0.6em 0; border-top: 1px solid var(--line); min-width: 0; }
  .head { gap: 0.5em; } .head .tick { margin: 0 0.3em 0 0; } .head button { padding: 0.2em 0.6em; }
  .name { overflow-wrap: anywhere; font-size: 1.05em; min-width: 8em; }
  .fields { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 15em), 1fr)); gap: 0.25em 1.5em; margin-top: 0.35em; }
  .f { display: flex; gap: 0.5em; min-width: 0; } .f.wide { grid-column: 1 / -1; }
  .lab { color: var(--soft); flex: none; width: 7.5em; }
  .val { min-width: 0; overflow-wrap: anywhere; } .under { display: block; }
  .offrow .name, .offrow .val { color: var(--soft); }
</style>
