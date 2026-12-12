<script lang="ts">
  // The family plan: who lives there, where to meet, whom to call, what each person takes, private notes; the cards that
  // set up a person's phone; the household's private channel; radios on this server set up for it; and printing.
  import { untrack } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import { KIND, LANGS, MEET, UNITS, base, here, tools } from './util'
  import { printJoin, printPlan, printWallet } from './print'
  let { meshfu, v, reload, words }: { meshfu: any; v: any; reload: () => void; words: () => Record<string, string> } = $props()
  const { say, api, attempt, stamp } = untrack(() => tools(meshfu))
  const admin = untrack(() => meshfu.me().role === 'admin')
  const langs: [string, string][] = untrack(() => {
    const have = meshfu.languages?.() as { code: string; name: string }[] | undefined
    return have?.length ? [LANGS[0], ...have.map((l) => [l.code, l.name] as [string, string])] : LANGS
  })

  let hid = $state(''), ed: any = $state(null), dirty = $state(false), busy = $state(false), newName = $state('')
  let card: any = $state(null), showQr = $state(false), withNotes = $state(false), radio = $state(''), radioName = $state(''), accounts = $state('')
  const house = $derived<any>(v.households.find((h: any) => h.id === hid) || null)
  $effect(() => { if (!house && v.households.length) hid = v.households[0].id })
  // a fresh copy to edit when the household changes on the server, unless there are changes here not saved yet
  $effect(() => { const h = house; untrack(() => { if (h && (!ed || ed.id !== h.id || !dirty)) { ed = JSON.parse(JSON.stringify(h)); dirty = false; accounts = (h.accounts || []).join(', ') } }) })

  const people = sorter<any>('household-people', {
    order: { label: 'As entered', get: (m) => ed?.members.indexOf(m), kind: 'order' },
    name: { label: 'Name', get: (m) => m.name },
    kind: { label: 'Who', get: (m) => KIND[m.kind] || m.kind },
  }, 'order')
  const callers = sorter<any>('household-call', {
    order: { label: 'As entered', get: (c) => ed?.call.indexOf(c), kind: 'order' },
    name: { label: 'Name', get: (c) => c.name },
  }, 'order')
  const radios = sorter<any>('household-radios', {
    label: { label: 'Name', get: (r) => r.label },
    protocol: { label: 'Kind', get: (r) => r.protocol },
    state: { label: 'Connected', get: (r) => r.state === 'connected', kind: 'flag' },
  }, 'label')

  const touch = () => (dirty = true)
  async function add(e: Event) {
    e.preventDefault()
    const h = await attempt(() => api('/api/household/households', 'POST', { name: newName, join: true }))
    if (h) { newName = ''; hid = (h as any).id; ed = null; reload() }
  }
  async function save() {
    busy = true
    const body = { ...ed, members: ed.members.map((m: any) => ({ ...m })) }
    const out = await attempt(() => api(`/api/household/households/${ed.id}`, 'PUT', body))
    busy = false
    if (out) { dirty = false; say('Saved.'); reload() }
  }
  async function spot(p: any) { const at = await here(); if (at) { p.lat = at.lat; p.lon = at.lon; touch() } else say('This device did not give a position.') }
  const addPerson = () => { ed.members = [...ed.members, { name: '', kind: 'adult', phone: '', takes: '', notes: '' }]; touch() }
  const addCall = () => { ed.call = [...ed.call, { name: '', phone: '', note: '' }]; touch() }
  async function makeCard(m: any) {
    if (dirty) return say('Save the plan first.')
    const out = await attempt(() => api(`/api/household/households/${ed.id}/members/${m.id}/card`, 'POST', { base_url: base() }))
    if (out) { card = out; reload() }
  }
  async function channel(again: boolean) {
    if (again && !confirm('Make a new key for the household channel? Phones and radios with the old one stop hearing the household until they get the new one, and every card made so far stops working.')) return
    if (await attempt(() => api(`/api/household/households/${ed.id}/channel`, 'POST', {}))) { say(again ? 'New key generated.' : 'Channel created.'); reload() }
  }
  async function setUp() {
    busy = true
    const out: any = await attempt(() => api(`/api/household/households/${ed.id}/radio`, 'POST', { radio, name: radioName || undefined }))
    busy = false
    if (out) { say(`Done on ${out.radio}: channel ${out.channel} in slot ${out.slot}.`); if (out.named) say(`Radio named ${out.named}.`); radioName = ''; reload() }
  }
  async function saveAccounts() {
    if (await attempt(() => api(`/api/household/households/${ed.id}/accounts`, 'PUT', { accounts: accounts.split(',').map((a) => a.trim()).filter(Boolean) }))) { say('Saved.'); reload() }
  }
  async function remove() {
    if (!confirm(`Remove ${ed.name}, its plan and its notes? This cannot be undone.`)) return
    if (await attempt(() => api(`/api/household/households/${ed.id}`, 'DELETE'))) { hid = ''; ed = null; reload() }
  }
</script>

{#if !v.households.length}
  <div class="card">
    <h3>Your household's plan</h3>
    <p>Write down, once, who lives with you, where to meet if you are apart, whom to call, and what each person takes. Print it for the fridge and as wallet cards, and hand each person a card that sets up their phone.</p>
    <form class="row wrap" onsubmit={add}><label class="grow">Household name<input bind:value={newName} maxlength="60" placeholder="for example: The Smiths" required /></label><button class="primary">Start the plan</button></form>
    <p class="small soft">Or open the card someone in your household gave you: it brings you in.</p>
  </div>
{:else if ed}
  {#if v.households.length > 1 || admin}
    <div class="row wrap">
      <label class="grow">Household<select bind:value={hid} onchange={() => { ed = null; dirty = false }}>{#each v.households as h (h.id)}<option value={h.id} translate="no">{h.name}</option>{/each}</select></label>
      {#if admin}<form class="row wrap" onsubmit={add}><input bind:value={newName} maxlength="60" placeholder="New household" aria-label="New household" required /><button>Add</button></form>{/if}
    </div>
  {/if}

  <div class="card">
    <h3>Home</h3>
    <label>Household name<input bind:value={ed.name} oninput={touch} maxlength="60" translate="no" /></label>
    <label>Address or how to find it<input bind:value={ed.home.where} oninput={touch} maxlength="200" translate="no" /></label>
    <div class="row wrap"><label class="grow">Home phone<input bind:value={ed.phone} oninput={touch} maxlength="30" inputmode="tel" translate="no" /></label>
      <button type="button" onclick={() => spot(ed.home)}>Use this device's position</button></div>
    {#if ed.home.lat != null}<p class="small soft">Position: <span translate="no">{ed.home.lat.toFixed(5)}, {ed.home.lon.toFixed(5)}</span> <button class="link" type="button" onclick={() => { ed.home.lat = ed.home.lon = null; touch() }}>Forget it</button></p>{/if}
  </div>

  <div class="card">
    <h3>Where to meet</h3>
    {#each MEET as [k, label, hint] (k)}
      <div class="line">
        <b>{label}</b><span class="small soft">{hint}</span>
        <div class="row wrap"><input class="grow" bind:value={ed.meet[k].name} oninput={touch} maxlength="80" placeholder="Place" aria-label={label} translate="no" />
          <input class="grow" bind:value={ed.meet[k].where} oninput={touch} maxlength="200" placeholder="Address or how to find it" aria-label="Address or how to find it" translate="no" /></div>
        <div class="row wrap"><button type="button" class="small" onclick={() => spot(ed.meet[k])}>I am there now: use this position</button>
          {#if ed.meet[k].lat != null}<span class="small soft" translate="no">{ed.meet[k].lat.toFixed(5)}, {ed.meet[k].lon.toFixed(5)}</span>
            <button class="link" type="button" onclick={() => meshfu.map.focus({ lat: ed.meet[k].lat, lon: ed.meet[k].lon, name: ed.meet[k].name || label })}>Show on the map</button>{/if}</div>
      </div>
    {/each}
  </div>

  <div class="card">
    <div class="row wrap"><h3 class="grow">Whom to call</h3>{#if ed.call.length > 1}<SortPick s={callers} />{/if}</div>
    <p class="small soft">Someone out of the area is often easier to reach after a disaster than someone nearby.</p>
    {#each callers.sort(ed.call) as c (c)}
      <div class="row wrap line"><input class="grow" bind:value={c.name} oninput={touch} maxlength="60" placeholder="Name" aria-label="Name" translate="no" />
        <input class="grow" bind:value={c.phone} oninput={touch} maxlength="30" inputmode="tel" placeholder="Phone" aria-label="Phone" translate="no" />
        <input class="grow" bind:value={c.note} oninput={touch} maxlength="100" placeholder="Note" aria-label="Note" translate="no" />
        <button type="button" onclick={() => { ed.call = ed.call.filter((x: any) => x !== c); touch() }}>Remove</button></div>
    {/each}
    <div><button type="button" onclick={addCall}>Add someone to call</button></div>
  </div>

  <div class="card">
    <div class="row wrap"><h3 class="grow">Who lives here</h3>{#if ed.members.length > 1}<SortPick s={people} />{/if}</div>
    {#each people.sort(ed.members) as m (m)}
      <div class="line">
        <div class="row wrap"><input class="grow" bind:value={m.name} oninput={touch} maxlength="60" placeholder="Name" aria-label="Name" translate="no" />
          <select bind:value={m.kind} onchange={touch} aria-label="Who">{#each Object.entries(KIND) as [k, label] (k)}<option value={k}>{label}</option>{/each}</select></div>
        {#if m.kind !== 'pet'}<input bind:value={m.phone} oninput={touch} maxlength="30" inputmode="tel" placeholder="Phone" aria-label="Phone" translate="no" />{/if}
        <input bind:value={m.takes} oninput={touch} maxlength="300" placeholder={m.kind === 'pet' ? 'Who takes them, and what (leash, carrier, food)' : 'What they take (for example: radio, water, medicines)'} aria-label="Items to take" translate="no" />
        <textarea bind:value={m.notes} oninput={touch} maxlength="2000" rows="2" placeholder="Private notes: medicines, allergies, what helps" aria-label="Private notes" translate="no"></textarea>
        <div class="row wrap">
          {#if m.id && m.kind !== 'pet'}<button type="button" onclick={() => makeCard(m)}>Card for their phone</button>
            {#if m.card}<span class="small soft">{m.card.used ? 'Card used.' : `Card ready until ${stamp(m.card.until)}.`}</span>{/if}
            {#if m.account}<span class="small soft">Account: <span translate="no">{m.account}</span></span>{/if}{/if}
          <button type="button" onclick={() => { ed.members = ed.members.filter((x: any) => x !== m); touch() }}>Remove</button>
        </div>
      </div>
    {/each}
    <div><button type="button" onclick={addPerson}>Add a person or a pet</button></div>
    <p class="small soft">Private notes stay on this server, sealed with its own key, and only this household and administrators see them. They are printed only if you tick it below.</p>
  </div>

  <div class="card">
    <h3>Household notes</h3>
    <textarea bind:value={ed.notes} oninput={touch} maxlength="2000" rows="3" placeholder="Private: where the spare key is, the water shut-off, the vet" aria-label="Household notes" translate="no"></textarea>
    <h4>What a card sets on a phone</h4>
    <div class="row wrap">
      <label class="grow">Language<select bind:value={ed.settings.lang} onchange={touch}>{#each langs as [code, name] (code)}<option value={code}>{name}</option>{/each}</select></label>
      <label class="grow">Units<select bind:value={ed.settings.units} onchange={touch}>{#each UNITS as [code, name] (code)}<option value={code}>{name}</option>{/each}</select></label>
    </div>
  </div>

  {#if dirty}<div class="savebar row wrap"><span class="grow">Changes not saved yet.</span><button class="primary" disabled={busy} onclick={save}>Save the plan</button>
    <button onclick={() => { ed = JSON.parse(JSON.stringify(house)); dirty = false }}>Undo</button></div>{/if}

  {#if card}
    <div class="card join">
      <div class="row wrap"><h3 class="grow">Card for <span translate="no">{card.person}</span></h3><button onclick={() => (card = null)}>Close</button></div>
      <div class="qrs"><figure>{@html card.qr}<figcaption>1. Scan with the phone's camera: it opens MeshFu and joins the household.</figcaption></figure>
        {#if card.channel?.meshtastic_qr}<figure>{@html card.channel.meshtastic_qr}<figcaption>2. Scan in the Meshtastic app: it adds the household channel.</figcaption></figure>{/if}
        {#if card.channel?.meshcore_qr}<figure>{@html card.channel.meshcore_qr}<figcaption>Or in the MeshCore app.</figcaption></figure>{/if}</div>
      <p class="small soft"><span>Works once. Valid until:</span> {stamp(card.until)}</p><p class="small soft">A new card ends this one. The codes hold the household's key: hand the card only to its person.</p>
      <div><button class="primary" onclick={() => printJoin(card, words())}>Print the card</button></div>
    </div>
  {/if}

  <div class="card">
    <h3>Household channel</h3>
    {#if !house.channel}
      <p>A private channel only your household's radios and phones can read. It is made with a random key; a person's card brings it to their phone.</p>
      <div><button class="primary" onclick={() => channel(false)}>Create channel</button></div>
    {:else}
      <p>Channel: <b translate="no">{house.channel.name}</b></p><p class="small soft"><span>Created:</span> {stamp(house.channel.made)}</p>
      <label class="tick"><input type="checkbox" checked={house.channel.precision > 0} onchange={async (e) => { if (await attempt(() => api(`/api/household/households/${ed.id}`, 'PUT', { share_positions: e.currentTarget.checked }))) reload() }} /> Phones that add it share their exact position on it</label>
      <div class="row wrap"><button onclick={() => (showQr = !showQr)}>{showQr ? 'Hide the codes' : 'Show the codes to add it'}</button><button onclick={() => channel(true)}>Generate new key</button></div>
      {#if showQr}<div class="qrs"><figure>{@html house.channel.meshtastic_qr}<figcaption>Meshtastic app</figcaption></figure>{#if house.channel.meshcore_qr}<figure>{@html house.channel.meshcore_qr}<figcaption>MeshCore app</figcaption></figure>{/if}</div>{/if}
    {/if}
  </div>

  {#if house.channel && v.radios.length}
    <div class="card">
      <div class="row wrap"><h3 class="grow">Set up a radio</h3><SortPick s={radios} /></div>
      <p class="small soft">Plug the radio into this server and wait until it shows as connected. MeshFu writes the household channel into a free slot (never the main one) and can name the radio after its person. Then the radio is ready: its person only plugs it in or pairs it with their phone.</p>
      <div class="row wrap">
        <label class="grow">Radio<select bind:value={radio}><option value="">Choose a radio</option>{#each radios.sort(v.radios) as r (r.id)}<option value={r.id} disabled={r.state !== 'connected'} translate="no">{r.label}{r.state !== 'connected' ? ' …' : ''}</option>{/each}</select></label>
        <label class="grow">Name it (optional)<input bind:value={radioName} maxlength="39" placeholder="for example: Bob" translate="no" /></label>
      </div>
      <div><button class="primary" disabled={!radio || busy} onclick={setUp}>Set up for the household</button></div>
    </div>
  {:else if house.channel && v.radios_missing?.length === 1}
    <p class="small soft">{v.radios_missing[0] === 'radios:read' ? 'To set up a radio here, an administrator must also grant this plugin the "radios:read" permission.' : 'To set up a radio here, an administrator must also grant this plugin the "radios:control" permission.'}</p>
  {/if}

  <div class="card">
    <h3>Print</h3>
    <label class="tick"><input type="checkbox" bind:checked={withNotes} /> Include private notes</label>
    <div class="row wrap"><button onclick={() => printPlan(house, words(), withNotes)}>Print the plan (one page)</button><button onclick={() => printWallet(house, words(), withNotes)}>Print wallet cards</button></div>
  </div>

  {#if admin}
    <div class="card">
      <h3>Accounts of this household</h3>
      <p class="small soft">The MeshFu accounts that see and change this plan, separated by commas. A card adds its person's account by itself.</p>
      <div class="row wrap"><input class="grow" bind:value={accounts} aria-label="Accounts" translate="no" /><button onclick={saveAccounts}>Save</button></div>
    </div>
  {/if}
  <div><button class="danger" onclick={remove}>Remove this household</button></div>
{/if}
