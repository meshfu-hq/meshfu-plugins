<script lang="ts">
  // The "TAK over the mesh" plugin's pane: the link between the TAK devices connected here and those reached over a
  // private mesh channel (another MeshFu server's, or ATAK phones with their own Meshtastic radio). Its state, the
  // devices heard over it, the local devices being reported, and the settings.
  // (it reaches MeshFu only through `meshfu`, the page interface, version 2)
  import { onMount, onDestroy } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const say = (t: string) => meshfu.say(t)
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  const role = $derived(meshfu.me().role), admin = $derived(role === 'admin'), can = $derived(role !== 'viewer')
  const ago = (t: number | null) => (t ? meshfu.format.ago(t) : '—')
  const EVERY = [2, 5, 10, 15, 30]
  let v = $state<any>(null), f = $state<any>({}), radios = $state<any[]>([]), busy = $state(false), tick = $state(0)
  let timer: ReturnType<typeof setInterval>, wait: ReturnType<typeof setTimeout>

  async function load(fill = false) {
    const out = await attempt(() => api('/api/tak-mesh'))
    if (!out) return
    const first = !v
    v = out
    if (first || fill) f = formOf(out)
  }
  // the settings as the form shows them: the channel where it is on the radio now (it is followed by its key)
  const formOf = (out: any) => ({ ...out.conf, channel: out.state.channel?.index ?? out.conf.channel, groups_out: (out.conf.groups_out || []).join(', ') })
  async function loadChoices() { if (admin) radios = ((await api('/api/tak-mesh/choices').catch(() => null)) || {}).radios || [] }
  let off: any, offGranted: any                              // taken away when the pane closes
  onMount(() => {
    off = meshfu.on('changed', () => { clearTimeout(wait); wait = setTimeout(() => load(), 400) })
    offGranted = meshfu.on('granted', () => load())
    load(); loadChoices()
    timer = setInterval(() => { if (document.visibilityState === 'visible') { tick++; load() } }, 20000)
  })
  onDestroy(() => { clearInterval(timer); clearTimeout(wait); if (typeof off === 'function') off(); if (typeof offGranted === 'function') offGranted() })

  const channels = $derived((radios.find((r) => r.id === f.radio)?.channels || []) as any[])
  const noPrivate = $derived(!!f.radio && channels.length > 0 && !channels.some((c) => c.private))
  // Meshtastic's own TAK packets can be chosen only on a radio that can send them
  const takOk = $derived(radios.length ? !!radios.find((r) => r.id === f.radio)?.tak_packets : !!v?.state.tak_packets && f.radio === v?.conf.radio)
  function pickRadio(id: string) {
    const r = radios.find((x) => x.id === id)
    f.radio = id; f.channel = (r?.channels || []).find((c: any) => c.private)?.index ?? null
    if (!r?.tak_packets) f.format = 'lines'
  }
  async function save() {
    const out = await attempt(() => api('/api/tak-mesh', 'PUT', { on: !!f.on, radio: f.radio || '', channel: f.channel, format: f.format, positions: !!f.positions, chat: !!f.chat, minutes: Number(f.minutes), most: Number(f.most), groups_out: String(f.groups_out || ''), group_in: String(f.group_in || '') }))
    if (out) { v = out; f = formOf(out); say('Saved.') }
  }
  async function sendNow() {
    busy = true
    const out = await attempt(() => api('/api/tak-mesh/send', 'POST', {}))
    busy = false
    if (!out) return
    v = out.view
    if (out.devices === 0) say('No TAK device connected here has a position to send.')
    else if (out.queued) say(out.queued === 1 ? 'Sending the position of 1 device.' : `Sending the positions of ${out.queued} devices, one TAK packet every 3 seconds.`)
    else say(out.devices === 1 ? 'Sent the position of 1 device.' : out.messages === 1 ? `Sent the positions of ${out.devices} devices in 1 message.` : `Sent the positions of ${out.devices} devices in ${out.messages} messages.`)
  }

  // the state of the link, each as one sentence
  const radioName = $derived(radios.find((r) => r.id === v?.conf.radio)?.label || v?.conf.radio || '')
  const status = $derived.by(() => {
    if (!v) return ''
    if (!v.conf.on) return 'The link is disabled.'
    if (v.dark) return 'MeshFu is dark: nothing is sent.'
    if (v.state.problem) return v.state.problem
    return `The link is enabled on the radio ${radioName}, channel ${v.state.channel?.name || v.conf.channel}.`
  })
  const packets = $derived(v?.conf.format === 'meshtastic')
  const sentText = (s: any) => !s ? 'Nothing yet'
    : s.kind === 'positions' ? (s.n === 1 ? 'The position of 1 device' : `The positions of ${s.n} devices`)
    : s.kind === 'position' ? `The position of ${s.name}`
    : s.kind === 'chat' ? (s.name ? `A chat line from ${s.name}` : 'A chat line from a device')
    : s.n === 1 ? 'A disconnect notice for 1 device' : `A disconnect notice for ${s.n} devices`
  const heardText = (h: any) => !h ? 'Nothing yet'
    : h.kind === 'position' ? (h.more ? `The position of ${h.name} and ${h.more} more` : `The position of ${h.name}`)
    : h.kind === 'chat' ? `A chat line from ${h.name}`
    : `A disconnect notice for ${h.name}`
  const STATE: Record<string, string> = { none: 'No position yet', new: 'Not sent yet', moved: 'Moved: goes in the next round', again: 'Goes again in the next round', same: 'Sent, has not moved' }

  // both lists sort by every column they show, either way
  const farSort = sorter<any>('tak-mesh-far', {
    name: { label: 'Name', get: (r) => r.name },
    team: { label: 'Team', get: (r) => r.team },
    heard: { label: 'Last heard', get: (r) => r.heard, kind: 'time' },
    via: { label: 'Through node', get: (r) => r.via },
    pos: { label: 'Position age', get: (r) => r.pos, kind: 'time' },
  }, 'heard')
  const localSort = sorter<any>('tak-mesh-local', {
    name: { label: 'Name', get: (r) => r.name },
    team: { label: 'Team', get: (r) => r.team },
    sent: { label: 'Last sent', get: (r) => r.sent, kind: 'time' },
    state: { label: 'State', get: (r) => STATE[r.state] || r.state },
  }, 'name')
  const far = $derived(farSort.sort(v?.far || []))
  const local = $derived(localSort.sort(v?.local || []))
</script>

<div class="page">
  <h2>TAK over the mesh</h2>
  {#if !v}<p class="soft">Loading…</p>
  {:else}
    {#if packets}<p class="small soft lead">Shares the positions and chat of the TAK devices connected here with ATAK phones that have their own Meshtastic radio, and shows those phones here, as Meshtastic TAK packets on one private mesh channel.</p>
    {:else}<p class="small soft lead">Shares the positions and chat of the TAK devices connected here with another MeshFu server, and shows that server's devices here, as short text messages on one private mesh channel. The other server needs this plugin and the same channel.</p>{/if}
    {#if v.missing?.length}<div class="card warn small"><strong>Some permissions are missing.</strong>{#each v.missing as m (m)} <span>{m}</span>{/each} <span>An administrator allows them in the Plugin manager (TAK over the mesh, Permissions…).</span>{#if admin} <button class="mini" onclick={() => meshfu.open({ permissions: true })}>Open permissions</button>{/if}</div>{/if}

    <div class="card">
      <h3>Mesh link</h3>
      <p class:bad={v.conf.on && (v.dark || !!v.state.problem)}>{status}</p>
      {#key tick}
        <div class="facts small">
          <div class="fact"><span class="soft">Last sent</span><span>{sentText(v.state.sent)}</span><span class="soft">{v.state.sent ? ago(v.state.sent.t) : ''}</span></div>
          <div class="fact"><span class="soft">Last heard</span><span>{heardText(v.state.heard)}</span><span class="soft">{v.state.heard ? `${ago(v.state.heard.t)}, through the node ${v.state.heard.via}` : ''}</span></div>
          <div class="fact"><span class="soft">{packets ? 'TAK packets in the last hour' : 'Messages in the last hour'}</span><span>{`${v.state.hour.sent} sent, ${v.state.hour.heard} read`}</span><span></span></div>
          {#if v.conf.on && v.conf.positions && v.state.next}<div class="fact"><span class="soft">Next positions</span><span>{meshfu.format.clock(v.state.next)}</span><span></span></div>{/if}
        </div>
      {/key}
      {#if v.state.note}<p class="small bad">{v.state.note}</p>{/if}
      {#if v.state.note_in}<p class="small soft">{v.state.note_in}</p>{/if}
      {#if v.state.compressed}<p class="small soft">{v.state.compressed === 1 ? '1 TAK packet arrived compressed, as radios with older firmware send them, and could not be read.' : `${v.state.compressed} TAK packets arrived compressed, as radios with older firmware send them, and could not be read.`}</p>{/if}
      {#if v.state.queued}<p class="small soft">{v.state.queued === 1 ? '1 position is waiting to be sent.' : `${v.state.queued} positions are waiting to be sent, one TAK packet every 3 seconds.`}</p>{/if}
      {#if v.state.waiting}<p class="small soft">{v.state.waiting === 1 ? '1 chat line is waiting for its turn.' : `${v.state.waiting} chat lines are waiting for their turn.`}</p>{/if}
      {#if v.state.dropped}<p class="small soft">{v.state.dropped === 1 ? '1 chat line was not sent since MeshFu started.' : `${v.state.dropped} chat lines were not sent since MeshFu started.`}</p>{/if}
      {#if can}<div class="row" style="margin-top:0.6em"><button class="primary" onclick={sendNow} disabled={busy || !v.conf.on || !v.conf.positions}>Send positions now</button>{#if !v.conf.on || !v.conf.positions}<span class="small soft">Enable the link and sending positions first.</span>{/if}</div>{/if}
    </div>

    <div class="card">
      <h3>{packets ? (far.length === 1 ? 'From the mesh (1 device)' : `From the mesh (${far.length} devices)`) : far.length === 1 ? 'From the other server (1 device)' : `From the other server (${far.length} devices)`}</h3>
      {#if far.length}
        <!-- a table on a wide screen; on a narrow one each device is a block of its own, with every column named -->
        <div class="narrow"><SortPick s={farSort} /></div>
        <div class="scroll"><table class="small">
          <thead><tr><SortTh s={farSort} key="name" /><SortTh s={farSort} key="team" /><SortTh s={farSort} key="heard" /><SortTh s={farSort} key="via" /><SortTh s={farSort} key="pos" /></tr></thead>
          <tbody>{#key tick}{#each far as r (r.id)}
            <tr class:old={!r.shown}><td class="who" translate="no">{r.name}</td><td class:none={!r.team}><span class="lab">Team</span><span>{r.team || '—'}</span></td><td><span class="lab">Last heard</span><span>{ago(r.heard)}</span></td>
              <td><span class="lab">Through node</span><span translate="no">{r.via}</span></td><td><span class="lab">Position age</span><span>{ago(r.pos)}</span></td></tr>
          {/each}{/key}</tbody>
        </table></div>
        <p class="small soft">Each is a contact on the map of every TAK device connected here, and can be written to from there. A name in gray is no longer on the maps: its position was not sent again in time.</p>
      {:else}<p class="soft">{!v.conf.on ? 'The link is disabled.' : packets ? 'No TAK packet was received yet.' : 'Nothing was heard from another server yet.'}</p>{/if}
    </div>

    <div class="card">
      <h3>{local.length === 1 ? 'TAK devices connected here (1)' : `TAK devices connected here (${local.length})`}</h3>
      {#if !(v.conf.on && v.conf.positions)}<p class="small soft">Their positions are not being sent: the link or sending positions is disabled.</p>{/if}
      {#if local.length}
        <div class="narrow"><SortPick s={localSort} /></div>
        <div class="scroll"><table class="small">
          <thead><tr><SortTh s={localSort} key="name" /><SortTh s={localSort} key="team" /><SortTh s={localSort} key="sent" /><SortTh s={localSort} key="state" /></tr></thead>
          <tbody>{#key tick}{#each local as r (r.id)}
            <tr><td class="who" translate="no">{r.name}</td><td class:none={!r.team}><span class="lab">Team</span><span>{r.team || '—'}</span></td><td class:none={!r.sent}><span class="lab">Last sent</span><span>{r.sent ? ago(r.sent) : '—'}</span></td>
              <td><span class="lab">State</span><span>{STATE[r.state] || r.state}</span></td></tr>
          {/each}{/key}</tbody>
        </table></div>
        <p class="small soft">A device's position is sent when it has moved more than about 30 m since it was last sent, or after three rounds.</p>
      {:else}<p class="soft">No TAK device is connected to this server.</p>{/if}
    </div>

    <div class="card">
      <h3>Settings</h3>
      {#if !admin}<p class="small soft">Only administrators change these settings.</p>{/if}
      <fieldset disabled={!admin}>
        <label class="row check"><input type="checkbox" bind:checked={f.on} style="width:auto" /> Enable the link</label>
        <div class="row wrap">
          <label class="row" style="margin:0">Radio <select value={f.radio || ''} onchange={(e) => pickRadio(e.currentTarget.value)} style="width:auto; max-width:14em"><option value="">Choose a radio</option>{#each radios as r (r.id)}<option value={r.id}>{r.label}</option>{/each}{#if f.radio && !radios.some((r) => r.id === f.radio)}<option value={f.radio}>{f.radio}</option>{/if}</select></label>
          <label class="row" style="margin:0">Channel <select value={f.channel ?? ''} onchange={(e) => (f.channel = e.currentTarget.value === '' ? null : Number(e.currentTarget.value))} style="width:auto; max-width:16em" disabled={!f.radio}><option value="">Choose a private channel</option>{#each channels as c (c.index)}<option value={c.index} disabled={!c.private}>{c.private ? (c.name || `Channel ${c.index}`) : `${c.name || `Channel ${c.index}`} (open: cannot be used)`}</option>{/each}{#if f.channel != null && !channels.some((c) => c.index === f.channel)}<option value={f.channel}>{f.name || `Channel ${f.channel}`}</option>{/if}</select></label>
        </div>
        {#if noPrivate}<p class="small bad">This radio has no private channel. Add one on the radio's Channels tab, with the same key as the other side uses.</p>{/if}
        <p class="small soft">Only a private channel can carry the link: what goes over it is where your people are and what they write. Anyone who has the channel's key can read it.</p>
        <div class="row wrap" style="margin-top:0.4em">
          <label class="row" style="margin:0">Link format <select bind:value={f.format} style="width:auto; max-width:15em"><option value="lines">Text lines</option><option value="meshtastic" disabled={!takOk && f.format !== 'meshtastic'}>Meshtastic TAK packets</option></select></label>
        </div>
        {#if f.radio && !takOk && f.format !== 'meshtastic'}<p class="small soft">This radio cannot send Meshtastic TAK packets.</p>{/if}
        <p class="small soft">Text lines work on any kind of radio, with another MeshFu server that has this plugin.</p>
        <p class="small soft">Meshtastic TAK packets work on a Meshtastic radio, with ATAK phones that have the Meshtastic plugin and their own radio, and with MeshFu servers set to this format.</p>
        <label class="row check"><input type="checkbox" bind:checked={f.positions} style="width:auto" /> Send the positions of the TAK devices connected here</label>
        <label class="row check"><input type="checkbox" bind:checked={f.chat} style="width:auto" /> Send their chat: what they say to everyone, and what they write to a contact received over the link</label>
        <div class="row wrap" style="margin-top:0.4em">
          <label class="row" style="margin:0">Send positions every <select bind:value={f.minutes} style="width:auto">{#each EVERY as n (n)}<option value={n}>{`${n} min`}</option>{/each}</select></label>
          <label class="row" style="margin:0">Devices per round <input type="number" min="1" max="40" bind:value={f.most} style="width:5em" /></label>
        </div>
        <label class="small" style="display:block;margin-top:0.5em">Only devices in these groups (names separated by commas; empty: every device)
          <input bind:value={f.groups_out} placeholder="Search, Medical" style="width:100%" /></label>
        <label class="small" style="display:block;margin-top:0.4em">Put the other site's devices in this group (empty: Everyone)
          <input bind:value={f.group_in} placeholder="Everyone" style="width:100%" /></label>
        <p class="small soft">Groups are set on the TAK devices pane. A group of the same name at the other site makes it one group across both sites.</p>
        {#if f.format === 'meshtastic'}<p class="small soft">Airtime is scarce: each position is a packet of its own, one every 3 seconds, and at most one chat line goes every 10 seconds. Nothing is sent while MeshFu is dark.</p>
        {:else}<p class="small soft">Airtime is scarce: a message carries about three positions, and at most one chat line goes every 10 seconds. Nothing is sent while MeshFu is dark.</p>{/if}
        {#if admin}<div class="row" style="margin-top:0.6em"><button class="primary" onclick={save}>Save</button></div>{/if}
      </fieldset>
      {#if f.format !== 'meshtastic'}<details class="small" style="margin-top:0.6em"><summary>What people on the channel see</summary>
        <p>The link's messages are plain text, so every kind of radio carries them. Someone who reads the channel on a radio sees lines like this one, with a name, a latitude and a longitude:</p>
        <p><code translate="no">MFT1 I5;Pk3f7ab,Alpha,44.50000,-72.50000,a400,tC;</code></p>
        <p>Chat between people on the channel is not carried to the TAK devices by this plugin.</p>
      </details>{/if}
    </div>
  {/if}
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; max-width: 58em; min-width: 0; } .wrap { flex-wrap: wrap; }
  .lead { margin: 0; }
  .warn { border-color: var(--bad); }
  .bad { color: var(--bad); }
  .facts { display: grid; grid-template-columns: auto 1fr; gap: 0.15em 0.8em; margin: 0.4em 0; }
  .fact { display: contents; } .fact > :nth-child(3) { grid-column: 2; margin-top: -0.15em; } .fact > :nth-child(3):empty { display: none; }
  .fact span { overflow-wrap: anywhere; min-width: 0; }
  .scroll { overflow-x: auto; max-height: 50vh; overflow-y: auto; margin-top: 0.4em; }
  table { width: 100%; border-collapse: collapse; } td { overflow-wrap: anywhere; }
  .lab, .narrow { display: none; }
  table :global(th) { text-align: left; position: sticky; top: 0; background: var(--panel); color: var(--soft); }
  table :global(th), td { padding: 0.25em 0.8em 0.25em 0; border-bottom: 1px solid var(--line); vertical-align: top; }
  table :global(th[aria-sort="ascending"]), table :global(th[aria-sort="descending"]) { color: var(--accent); }
  .old td { color: var(--soft); }
  fieldset { border: 0; padding: 0; margin: 0; min-width: 0; }
  fieldset label { min-width: 0; max-width: 100%; } select, input[type="number"] { max-width: 100%; min-width: 0; }
  code { overflow-wrap: anywhere; }
  @media (max-width: 640px) {
    .narrow { display: block; margin-top: 0.4em; } .scroll { overflow: visible; max-height: none; }
    table, tbody, tr, td { display: block; } thead { display: none; }
    tr { padding: 0.4em 0; border-bottom: 1px solid var(--line); } td { border: 0; padding: 0.1em 0; } td.none { display: none; } td.who { font-weight: 600; }
    .lab { display: inline; color: var(--soft); margin-right: 0.5em; }
  }
</style>
