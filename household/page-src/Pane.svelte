<script lang="ts">
  // The Household plugin's pane: the family plan, our street and weekend groups, and opening a card.
  import { untrack } from 'svelte'
  import { tools } from './util'
  import Plan from './Plan.svelte'
  import Street from './Street.svelte'
  import Groups from './Groups.svelte'
  import { onCode, takeCode } from './join'
  let { meshfu }: { meshfu: any } = $props()
  const { say, api, attempt } = untrack(() => tools(meshfu))

  let v: any = $state(null), tab = $state('plan'), wait: any = null
  let code = $state(untrack(() => takeCode())), joined: any = $state(null), streetCode = $state(''), paste = $state(''), pasting = $state(false)
  async function load() { v = (await attempt(() => api('/api/household'))) || v }
  $effect(() => {
    load()
    const off = meshfu.on('changed', () => { clearTimeout(wait); wait = setTimeout(load, 400) })
    const every = setInterval(load, 60000)
    const offCode = onCode((c) => (code = c))
    return () => { off?.(); offCode(); clearInterval(every); clearTimeout(wait) }
  })

  const clean = (c: string) => c.trim().replace(/^.*[?&]join=([^#&\s]+).*$/, '$1')
  async function join() {
    const out: any = await attempt(() => api('/api/household/join', 'POST', { code: clean(code) }))
    if (!out) return
    if (out.kind === 'street') { streetCode = clean(code); tab = 'street'; code = ''; return say('Choose your household below to join the street.') }
    joined = out; code = ''
    tab = out.kind === 'group' ? 'groups' : 'plan'
    load()
  }
  const hasSettings = $derived(!!(joined?.settings && (joined.settings.lang || joined.settings.units)))
  async function apply() { await meshfu.usePrefs?.(joined.settings); joined = { ...joined, settings: null }; say('Done.') }

  // the words the printouts use, here so that the page puts them into the reader's language before printing
  let wordsEl: HTMLElement | undefined = $state()
  function words(): Record<string, string> {
    const out: Record<string, string> = {}
    wordsEl?.querySelectorAll('[data-w]').forEach((e) => { out[(e as HTMLElement).dataset.w!] = (e.textContent || '').trim() })
    return out
  }
</script>

<div class="page">
  <h2>Household</h2>

  {#if code}
    <div class="card ask">
      <h3>Open this card?</h3>
      <p>It joins the account you are signed in with to what the card is for: a household, a street or a group. Only open a card someone you know gave you.</p>
      <div class="row wrap"><button class="primary" onclick={join}>Open the card</button><button onclick={() => (code = '')}>Not now</button></div>
    </div>
  {/if}
  {#if joined}
    <div class="card ask">
      <h3><span>{joined.kind === 'group' ? 'You joined the group:' : 'You joined the household:'}</span> <span translate="no">{joined.name}</span></h3>
      {#if joined.channel?.meshtastic_qr}<p>To hear it on your radio, scan this in the Meshtastic app (or the MeshCore app).</p>
        <div class="qrs"><figure>{@html joined.channel.meshtastic_qr}<figcaption>Meshtastic app</figcaption></figure>{#if joined.channel.meshcore_qr}<figure>{@html joined.channel.meshcore_qr}<figcaption>MeshCore app</figcaption></figure>{/if}</div>{/if}
      {#if hasSettings}<p>{joined.settings.lang && joined.settings.units ? "The card also sets this page's language and units." : joined.settings.lang ? "The card also sets this page's language." : "The card also sets this page's units."}</p>
        <div class="row wrap"><button class="primary" onclick={apply}>Use them</button><button onclick={() => (joined = { ...joined, settings: null })}>Keep mine</button></div>{/if}
      <div><button onclick={() => (joined = null)}>Close</button></div>
    </div>
  {/if}

  {#if !v}<p class="soft">Loading…</p>
  {:else}
    <div class="tabs" role="tablist">
      <button role="tab" aria-selected={tab === 'plan'} class:on={tab === 'plan'} onclick={() => (tab = 'plan')}>Family plan</button>
      <button role="tab" aria-selected={tab === 'street'} class:on={tab === 'street'} onclick={() => (tab = 'street')}>Our street</button>
      <button role="tab" aria-selected={tab === 'groups'} class:on={tab === 'groups'} onclick={() => (tab = 'groups')}>Groups</button>
    </div>
    {#if tab === 'plan'}<Plan {meshfu} {v} reload={load} {words} />
    {:else if tab === 'street'}{#key streetCode}<Street {meshfu} {v} reload={load} code={streetCode} />{/key}
    {:else}<Groups {meshfu} {v} reload={load} />{/if}
    {#if !code}
      {#if pasting}<form class="row wrap" onsubmit={(e) => { e.preventDefault(); code = paste; paste = ''; pasting = false }}><input class="grow" bind:value={paste} placeholder="The card's code or link" aria-label="The card's code or link" autocomplete="off" required /><button>Open</button></form>
      {:else}<div><button class="link" onclick={() => (pasting = true)}>Have a card's code or link? Open it here</button></div>{/if}
    {/if}
  {/if}

  <div hidden bind:this={wordsEl} aria-hidden="true">
    <span data-w="title">Family emergency plan</span><span data-w="walletTitle">Wallet cards</span><span data-w="made">Printed</span>
    <span data-w="meetHead">Where to meet</span><span data-w="near">Near home</span><span data-w="neighborhood">In the neighborhood</span><span data-w="away">Out of the area</span>
    <span data-w="callHead">Whom to call</span><span data-w="peopleHead">Who lives here</span><span data-w="name">Name</span><span data-w="phone">Phone</span><span data-w="note">Note</span>
    <span data-w="kind">Who</span><span data-w="takes">Takes</span><span data-w="notes">Notes</span><span data-w="notesHead">Household notes</span>
    <span data-w="k_adult">Adult</span><span data-w="k_child">Child</span><span data-w="k_older">Older adult</span><span data-w="k_pet">Pet</span>
    <span data-w="channelHead">Household channel</span><span data-w="channelSays">On the radio, the household talks on the channel</span>
    <span data-w="foot">Keep a copy on the fridge and one in each grab bag. Go over it together twice a year.</span><span data-w="cut">Cut along the dashed lines.</span>
    <span data-w="joinTitle">Card for</span><span data-w="joinStep">Join the household</span><span data-w="joinHow">Scan with the phone's camera: it opens MeshFu. Sign in, then open the card.</span>
    <span data-w="until">Works once. Valid until:</span><span data-w="radioStep">Meshtastic app</span><span data-w="radioHow">In the app, scan this code to add the household channel.</span>
    <span data-w="meshcoreStep">MeshCore app</span><span data-w="meshcoreHow">In the app, scan this code to add the household channel.</span>
    <span data-w="secret">These codes hold the household's key: keep the card safe, and ask for a new one if it is lost.</span>
  </div>
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; max-width: 52em; box-sizing: border-box; }
  .page :global(.card) { border: 1px solid var(--line); border-radius: 8px; padding: 0.8em; display: flex; flex-direction: column; gap: 0.45em; min-width: 0; }
  .page :global(.card.over) { opacity: 0.7; }
  .page :global(.ask) { border-color: var(--accent); }
  .page :global(.row) { display: flex; gap: 0.5em; align-items: center; min-width: 0; }
  .page :global(.wrap) { flex-wrap: wrap; } .page :global(.grow) { flex: 1; min-width: 0; }
  .page :global(.line) { padding: 0.45em 0; border-bottom: 1px solid var(--line); display: flex; flex-direction: column; gap: 0.3em; min-width: 0; overflow-wrap: anywhere; }
  .page :global(label) { display: flex; flex-direction: column; gap: 0.15em; margin: 0; min-width: 0; }
  .page :global(label.tick) { flex-direction: row; align-items: center; gap: 0.4em; } .page :global(label.tick input) { width: auto; }
  .page :global(.items) { display: flex; flex-wrap: wrap; gap: 0.25em 0.5em; } .page :global(.items .item:not(:last-child)::after) { content: ','; }
  .page :global(.ticks) { display: grid; grid-template-columns: repeat(auto-fill, minmax(12em, 1fr)); gap: 0.2em 0.8em; }
  .page :global(.form) { border: 1px solid var(--line); border-radius: 8px; padding: 0.7em; display: flex; flex-direction: column; gap: 0.4em; }
  .page :global(.bad) { color: var(--bad, #c0392b); font-weight: 600; } .page :global(.okc) { color: #27ae60; font-weight: 600; }
  .page :global(h3), .page :global(h4) { margin: 0.2em 0; }
  .page :global(select), .page :global(input:not([type=checkbox])), .page :global(textarea) { max-width: 100%; box-sizing: border-box; }
  .page :global(textarea) { width: 100%; font: inherit; }
  .page :global(.qrs) { display: flex; flex-wrap: wrap; gap: 0.8em; }
  .page :global(.qrs figure) { margin: 0; width: 11em; max-width: 100%; display: flex; flex-direction: column; gap: 0.3em; }
  .page :global(.qrs svg) { width: 100%; height: auto; background: #fff; border-radius: 4px; }
  .page :global(.qrs figcaption) { font-size: 0.85em; }
  .page :global(.savebar) { position: sticky; bottom: 0; background: var(--bg); border: 1px solid var(--accent); border-radius: 8px; padding: 0.5em 0.7em; z-index: 1; }
  .page :global(button.link) { border: 0; background: none; padding: 0; color: var(--accent); cursor: pointer; text-decoration: underline; font: inherit; }
  .page :global(button.danger) { color: var(--bad, #c0392b); }
  .page :global(details summary) { cursor: pointer; padding: 0.3em 0; }
  .page :global(.three) { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 0.5em; }
  .page :global(.big) { font-size: 1.05em; font-weight: 700; padding: 0.8em 0.3em; border-radius: 10px; white-space: normal; }
  .page :global(.big.ok) { background: color-mix(in srgb, #27ae60 22%, var(--bg)); } .page :global(.big.help) { background: color-mix(in srgb, #c0392b 25%, var(--bg)); }
  .tabs { display: flex; flex-wrap: wrap; gap: 0.3em; }
  .tabs button { border-radius: 999px; padding: 0.3em 0.9em; } .tabs button.on { background: var(--accent); color: var(--bg); border-color: var(--accent); }
  @media (max-width: 420px) { .page { padding: 0.6em; } .page :global(.three) { grid-template-columns: 1fr; } .page :global(.qrs figure) { width: 100%; } }
</style>
