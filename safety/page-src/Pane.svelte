<script lang="ts">
  // The Safety plugin's pane. Everyone: I'm OK with one press, their own check-ins and settings, and the people of
  // their circles. Operators also run sweeps and nets; administrators set it all up.
  import { untrack } from 'svelte'
  import { here, localInput, sendsPosition, setSendsPosition, tools, zone } from './util'
  import Hint from '../../lib/Hint.svelte'
  import People from './People.svelte'
  import Sweeps from './Sweeps.svelte'
  import Nets from './Nets.svelte'
  import Setup from './Setup.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const { say, api, attempt, time, stamp } = untrack(() => tools(meshfu))
  const role = untrack(() => meshfu.me().role)
  const staff = role === 'operator' || role === 'admin', admin = role === 'admin'

  let v: any = $state(null), tab = $state('me'), busy = $state(false)
  let wait: any = null
  async function load() { v = (await attempt(() => api('/api/safety'))) || v }
  $effect(() => {
    load()
    const off = meshfu.on('changed', () => { clearTimeout(wait); wait = setTimeout(load, 400) })
    const every = setInterval(load, 60000)
    return () => { off?.(); clearInterval(every); clearTimeout(wait) }
  })

  // ---- I'm OK, with one press
  let circle = $state(''), note = $state(''), drill = $state(false), code = $state(''), withPos = $state(sendsPosition())
  $effect(() => { if (v && !circle) circle = v.me.default_circle || v.circles[0]?.id || '' })
  async function press(state: string) {
    if (busy) return
    busy = true
    const pos = withPos ? await here() : null
    const out = await attempt(() => api('/api/safety/status', 'POST', { state, circle, note, drill, code: code || undefined, ...(pos || {}) }))
    busy = false
    if (out) { say(state === 'ok' ? 'Sent: OK.' : state === 'help' ? 'Sent: you need help.' : 'Sent: please pick me up.'); note = ''; code = ''; load() }
  }

  // ---- check-ins
  const mine = $derived<any[]>((v?.timers || []).filter((t: any) => t.account === v.me.name && (t.state === 'open' || t.state === 'missed')))
  const asks = $derived<any[]>((v?.sweeps || []).filter((s: any) => s.state === 'open' && v.me.person != null && s.members.some((m: any) => m.id === v.me.person) && !s.answers[String(v.me.person)]))
  let plan: any = $state(null), inCode = $state('')
  function newPlan() { plan = { what: '', where: '', with: '', due: localInput(Date.now() / 1000 + 3 * 3600), grace_min: v?.grace_min ?? 15, remind_min: 0, circle: circle || v?.me.default_circle || '', drill: false } }
  async function savePlan(e: Event) {
    e.preventDefault()
    const due = new Date(plan.due).getTime() / 1000
    if (!isFinite(due)) return say('Choose when you will check in.')
    if (await attempt(() => api('/api/safety/timers', 'POST', { ...plan, due, zone: zone() }))) { plan = null; say('Check-in set.'); load() }
  }
  async function checkIn(t: any) {
    const pos = withPos ? await here() : null
    if (await attempt(() => api(`/api/safety/timers/${t.id}/checkin`, 'POST', { code: inCode || undefined, ...(pos || {}) }))) { inCode = ''; say('Checked in.'); load() }
  }
  async function later(t: any, minutes: number) { if (await attempt(() => api(`/api/safety/timers/${t.id}/extend`, 'POST', { due: Math.max(t.due, Date.now() / 1000) + minutes * 60 }))) { say('Check-in moved.'); load() } }
  async function cancel(t: any) { if (confirm('Cancel this check-in? Nobody is notified.') && (await attempt(() => api(`/api/safety/timers/${t.id}`, 'DELETE')))) { say('Cancelled.'); load() } }

  // ---- my settings
  let duress = $state(''), checkCode = $state('')
  async function saveMe(body: any, done = 'Saved.') { const out = await attempt(() => api('/api/safety/me', 'PUT', { ...body, zone: zone() })); if (out) { say(done); load() } return out }
</script>

<div class="page">
  <h2>Safety</h2>
  {#if !v}<p class="soft">Loading…</p>
  {:else}
    <div class="tabs" role="tablist">
      <button role="tab" aria-selected={tab === 'me'} class:on={tab === 'me'} onclick={() => (tab = 'me')}>Me</button>
      <button role="tab" aria-selected={tab === 'people'} class:on={tab === 'people'} onclick={() => (tab = 'people')}>People</button>
      {#if staff}<button role="tab" aria-selected={tab === 'sweep'} class:on={tab === 'sweep'} onclick={() => (tab = 'sweep')}>Are you OK?</button>
        <button role="tab" aria-selected={tab === 'net'} class:on={tab === 'net'} onclick={() => (tab = 'net')}>Net control</button>{/if}
      {#if admin}<button role="tab" aria-selected={tab === 'setup'} class:on={tab === 'setup'} onclick={() => (tab = 'setup')}>Setup</button>{/if}
    </div>

    {#if tab === 'me'}
      {#if !v.circles.length}<p class="soft">No circles yet. An administrator creates circles of people (Household, Our street) under Setup; then you can notify them.</p>{/if}
      {#if asks.length}<div class="card ask"><p class="big1">{asks[0].drill ? 'Drill: are you OK?' : 'Are you OK?'}</p><p class="small soft">Answer with the buttons below.</p></div>{/if}
      <div class="card">
        <h3>Share your status</h3>
        <div class="three">
          <button class="big ok" disabled={busy || !circle} onclick={() => press('ok')}>I'm OK</button>
          <button class="big help" disabled={busy || !circle} onclick={() => press('help')}>I need help</button>
          <button class="big pick" disabled={busy || !circle} onclick={() => press('pickup')}>Pick me up</button>
        </div>
        <div class="row wrap">
          <label class="grow">Notify<select bind:value={circle}>{#each v.circles as c (c.id)}<option value={c.id} translate="no">{c.name}</option>{:else}<option value="">No circle yet</option>{/each}</select></label>
          <label class="grow">Note (optional)<input bind:value={note} maxlength="80" placeholder="for example: at the north gate" /></label>
        </div>
        {#if v.me.ask_code}<label>Your check-in code<input type="password" bind:value={code} autocomplete="off" inputmode="text" /></label>{/if}
        <label class="tick"><input type="checkbox" bind:checked={withPos} onchange={() => setSendsPosition(withPos)} /> Send this device's position<Hint text="Adds where this phone or computer is now, so the people you tell can find you. Off sends your radio's last known position, if there is one." /></label>
        <label class="tick"><input type="checkbox" bind:checked={drill} /> This is a drill<Hint text="Marks the message DRILL, so nobody takes it for a real call. Use it to practice." /></label>
      </div>

      <div class="card">
        <div class="row head"><h3 class="grow">Your check-ins</h3>{#if !plan}<button class="primary" onclick={newPlan}>New check-in</button>{/if}</div>
        <p class="small soft">Say when you will be back. If you have not checked in by then (and the grace time after it), the people you chose are told, with your last known position.</p>
        {#each mine as t (t.id)}
          <div class="line">
            <div class:bad={t.state === 'missed'}>{t.state === 'missed' ? `Overdue since ${time(t.due)}: the people you chose have been told.` : `Check in by ${stamp(t.due)}.`}</div>
            {#if t.what || t.where || t.with}<div class="small soft" translate="no">{[t.what, t.where, t.with].filter(Boolean).join(' · ')}</div>{/if}
            {#if t.drill}<div class="small soft">Drill</div>{/if}
            {#if v.me.ask_code}<input type="password" bind:value={inCode} placeholder="Your check-in code" aria-label="Your check-in code" autocomplete="off" />{/if}
            <div class="row wrap"><button class="primary" onclick={() => checkIn(t)}>Check in now</button>
              {#if t.state === 'open'}<button onclick={() => later(t, 30)}>30 minutes later</button><button onclick={() => later(t, 60)}>An hour later</button>{/if}
              <button class="danger" onclick={() => cancel(t)}>Cancel</button></div>
          </div>
        {:else}<p class="soft">No open check-in.</p>{/each}
        {#if plan}
          <form class="form" onsubmit={savePlan}>
            <label>What (optional)<input bind:value={plan.what} maxlength="120" placeholder="for example: Going up the mountain" /></label>
            <label>Where, or the route (optional)<input bind:value={plan.where} maxlength="200" placeholder="for example: Long Trail to the summit and back" /></label>
            <label>With whom (optional)<input bind:value={plan.with} maxlength="120" /></label>
            <label>Back by<input type="datetime-local" bind:value={plan.due} required /></label>
            <div class="row wrap">
              <label class="grow">Grace time<select bind:value={plan.grace_min}>{#each [0, 15, 30, 60, 120] as m}<option value={m}>{m ? `${m} minutes` : 'None'}</option>{/each}</select></label>
              <label class="grow">Remind my radio<select bind:value={plan.remind_min}><option value={0}>No reminder</option>{#each [15, 30, 60] as m}<option value={m}>{`${m} minutes before`}</option>{/each}</select></label>
            </div>
            <label>Notify<select bind:value={plan.circle}>{#each v.circles as c (c.id)}<option value={c.id} translate="no">{c.name}</option>{/each}</select></label>
            <label class="tick"><input type="checkbox" bind:checked={plan.drill} /> This is a drill</label>
            <div class="row"><button class="primary">Set the check-in</button><button type="button" onclick={() => (plan = null)}>Cancel</button></div>
          </form>
        {/if}
      </div>

      <div class="card">
        <h3>Your settings</h3>
        {#if v.me.person != null}<p class="small soft">{`You are ${v.me.person_name} in the contacts.`}</p>{:else}<p class="small soft">Your account is not linked to a contact yet. An administrator links it under Setup, so that your radio's position and answers count as yours.</p>{/if}
        <label>Notify by default<Hint text="The circle of people told when you press I'm OK, I need help or Pick me up, and when you miss a check-in." /><select value={v.me.circle} onchange={(e) => saveMe({ circle: e.currentTarget.value })}><option value="">The first circle I am in</option>{#each v.circles as c (c.id)}<option value={c.id} translate="no">{c.name}</option>{/each}</select></label>
        <h4>Duress code</h4>
        <p class="small soft">A word, phrase or PIN that only you know. Send it from your radio as the whole message or right after OK (for example: OK and then your code), or enter it in place of your check-in code. Everything looks as usual on your screen, while the people you choose are told quietly, with your position. They are never told on a channel your radio may be on.</p>
        <p class="small">{v.me.has_duress ? 'Your duress code is set.' : 'No duress code set.'}</p>
        <div class="row wrap"><input class="grow" type="password" bind:value={duress} placeholder="New duress code" aria-label="New duress code" autocomplete="off" />
          <button onclick={async () => { if (await saveMe({ duress }, 'Duress code saved.')) duress = '' }} disabled={!duress}>Save</button>
          {#if v.me.has_duress}<button class="danger" onclick={() => saveMe({ duress: '' }, 'Duress code removed.')}>Remove</button>{/if}</div>
        <label>Notify on duress<Hint text="Who is told quietly when your duress code is used. They get your position; nothing shows on your own screen." /><select value={v.me.duress_circle} onchange={(e) => saveMe({ duress_circle: e.currentTarget.value })}><option value="">My default circle</option>{#each v.circles as c (c.id)}<option value={c.id} translate="no">{c.name}</option>{/each}</select></label>
        <h4>Check-in code</h4>
        <p class="small soft">Optionally require a code to check in and to use the buttons above. Your duress code also works in its place.</p>
        <p class="small">{v.me.has_code ? 'Your check-in code is set.' : 'No check-in code set.'}</p>
        <div class="row wrap"><input class="grow" type="password" bind:value={checkCode} placeholder="New check-in code" aria-label="New check-in code" autocomplete="off" />
          <button onclick={async () => { if (await saveMe({ code: checkCode }, 'Check-in code saved.')) checkCode = '' }} disabled={!checkCode}>Save</button>
          {#if v.me.has_code}<button class="danger" onclick={() => saveMe({ code: '', ask_code: false }, 'Check-in code removed.')}>Remove</button>{/if}</div>
        <label class="tick"><input type="checkbox" checked={v.me.ask_code} disabled={!v.me.has_code} onchange={(e) => saveMe({ ask_code: e.currentTarget.checked })} /> Ask for my check-in code<Hint text="Checking in and the buttons above then need your code, so someone else holding your phone cannot use them for you." /></label>
      </div>
    {:else if tab === 'people'}
      <People {meshfu} {v} reload={load} />
    {:else if tab === 'sweep' && staff}
      <Sweeps {meshfu} {v} reload={load} />
    {:else if tab === 'net' && staff}
      <Nets {meshfu} {v} reload={load} />
    {:else if tab === 'setup' && admin}
      <Setup {meshfu} {v} reload={load} />
    {/if}
  {/if}
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; max-width: 52em; box-sizing: border-box; }
  .page :global(.card) { border: 1px solid var(--line); border-radius: 8px; padding: 0.8em; display: flex; flex-direction: column; gap: 0.4em; min-width: 0; }
  .page :global(.row) { display: flex; gap: 0.5em; align-items: center; min-width: 0; }
  .page :global(.wrap) { flex-wrap: wrap; } .page :global(.grow) { flex: 1; min-width: 0; }
  .page :global(.line) { padding: 0.45em 0; border-bottom: 1px solid var(--line); display: flex; flex-direction: column; gap: 0.25em; min-width: 0; overflow-wrap: anywhere; }
  .page :global(label) { display: flex; flex-direction: column; gap: 0.15em; margin: 0; min-width: 0; }
  .page :global(label.tick) { flex-direction: row; align-items: center; gap: 0.4em; } .page :global(label.tick input) { width: auto; }
  .page :global(.form) { border: 1px solid var(--line); border-radius: 8px; padding: 0.7em; display: flex; flex-direction: column; gap: 0.4em; }
  .page :global(.bad) { color: var(--bad, #c0392b); font-weight: 600; }
  .page :global(h3), .page :global(h4) { margin: 0.2em 0; } .head h3 { margin: 0; }
  .page :global(select), .page :global(input:not([type=checkbox])) { max-width: 100%; box-sizing: border-box; }
  .tabs { display: flex; flex-wrap: wrap; gap: 0.3em; }
  .tabs button { border-radius: 999px; padding: 0.3em 0.9em; } .tabs button.on { background: var(--accent); color: var(--bg); border-color: var(--accent); }
  .three { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 0.5em; }
  .big { font-size: 1.1em; font-weight: 700; padding: 0.9em 0.3em; border-radius: 10px; white-space: normal; }
  .big.ok { background: color-mix(in srgb, #27ae60 22%, var(--bg)); } .big.help { background: color-mix(in srgb, #c0392b 25%, var(--bg)); } .big.pick { background: color-mix(in srgb, #e67e22 25%, var(--bg)); }
  .ask { border-color: var(--accent); } .big1 { font-size: 1.3em; font-weight: 700; margin: 0; }
  @media (max-width: 420px) { .three { grid-template-columns: 1fr; } .page { padding: 0.6em; } }
</style>
