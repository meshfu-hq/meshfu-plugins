<script lang="ts">
  // The Automation plugin's pane: rules, areas and notification addresses. Administrators only.
  // (a plugin now: it reaches MeshFu only through `meshfu`, the page interface, version 2; the radios, channels and
  // nodes it offers come with its own view, as far as its grants allow)
  import { sorter } from '../../lib/sorting.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  const say = (t: string) => meshfu.say(t)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  let v: any = $state(null), edit: any = $state(null), area = $state({ name: '', where: '', radius_m: 500 }), dest = $state({ name: '', url: '' })
  const radios = $derived<any[]>(v?.radios || [])
  const nodeName = (rid: string, id: string) => (v?.nodes?.[rid] || []).find((n: any) => n.id === id)?.name || id
  const admin = meshfu.me().role === 'admin'
  const WHEN: [string, string][] = [['message', 'a message arrives'], ['new_node', 'a node is heard for the first time'], ['enter', 'a node enters an area'], ['leave', 'a node leaves an area'],
    ['battery', 'a node\'s battery falls to a level'], ['reading', 'a node\'s reading goes above or below a value'], ['alert', 'the server raises an operational alert']]
  // readings radios report (Meshtastic's environment and power sensors); any other name can be typed
  const READINGS: [string, string][] = [['temperature', 'Temperature (°C)'], ['relative_humidity', 'Humidity (%)'], ['voltage', 'Voltage (V)'], ['current', 'Current (mA)'],
    ['barometric_pressure', 'Air pressure (hPa)'], ['lux', 'Light (lux)'], ['iaq', 'Air quality (IAQ)']]
  const ONE_NODE = ['enter', 'leave', 'battery', 'reading']
  const THEN: [string, string][] = [['reply', 'answer the sender directly'], ['send', 'send a message'], ['alert', 'show an alert on the page'], ['notify', 'send a notification outside']]
  const stamp = (t: number) => meshfu.format.date(t) + ' ' + meshfu.format.time(t)
  // "Containing": try the rule's text on a sample message (the plugin's own matcher, so the answer is the rule's)
  let sample = $state(''), tried = $state<any>(null)
  // {match} first, then {1} {2}…, then named groups (an object puts number-like names first by itself)
  const capOrder = (c: Record<string, string>) => Object.entries(c).sort(([a], [b]) => (a === 'match' ? -1 : b === 'match' ? 1 : /^\d+$/.test(a) && /^\d+$/.test(b) ? +a - +b : /^\d+$/.test(a) ? -1 : /^\d+$/.test(b) ? 1 : a.localeCompare(b)))
  async function tryMatch() { tried = await attempt(() => api('/api/automation/match-test', 'POST', { match: edit.when.match, contains: edit.when.contains, text: sample })) }
  async function load() { v = (await attempt(() => api('/api/automation'))) || v }
  async function put(body: any, done = 'Saved.') { const out = await attempt(() => api('/api/automation', 'PUT', body)); if (out) { v = out; say(done) } return out }
  $effect(() => { if (admin) load() })

  const blank = () => ({ id: '', name: '', on: true, rest_s: 300, when: { type: 'message', radio: '', who: 'all', where: 'any', channel: 0, contains: '', match: 'words', sender: '', area: v?.areas[0]?.id || '', below: 20, key: 'temperature', op: 'above', value: 0, node: '' },
    then: { type: 'reply', text: '', radio: radios[0]?.id || '', channel: 1, peer: '', to: v?.notify[0]?.id || '', target: 'channel' } })
  function open(r?: any) { edit = r ? { ...blank(), ...JSON.parse(JSON.stringify(r)), when: { ...blank().when, match: 'text', ...r.when }, then: { ...blank().then, ...r.then, target: r.then.peer ? 'node' : 'channel' } } : blank() }
  async function saveRule(e: Event) {
    e.preventDefault()
    const r = JSON.parse(JSON.stringify(edit))
    if (r.then.target === 'channel') r.then.peer = ''
    const rules = r.id ? v.rules.map((x: any) => (x.id === r.id ? r : x)) : [...v.rules, r]
    if (await put({ rules })) edit = null
  }
  const privateChannels = (rid: string) => ((radios.find((r: any) => r.id === rid)?.channels || []) as any[]).filter((c) => c.private)
  const areaName = (id: string) => v.areas.find((a: any) => a.id === id)?.name || '?'
  // a rule in words: whole sentences, each with its values in it, so each can be translated as it stands
  function words(r: any): string[] {
    const w = r.when, t = r.then, out: string[] = []
    out.push(w.type === 'message' ? (w.where === 'direct' ? 'Fires on a direct message.' : w.where === 'channel' ? `Fires on a message on channel ${w.channel ?? 0}.` : 'Fires on any message.')
      : w.type === 'new_node' ? 'Fires when a node is heard for the first time.' : w.type === 'enter' ? `Fires when a node enters ${areaName(w.area)}.` : w.type === 'leave' ? `Fires when a node leaves ${areaName(w.area)}.`
      : w.type === 'battery' ? `Fires when a battery falls to ${w.below}%.` : w.type === 'reading' ? (w.op === 'below' ? `Fires when a ${w.key} reading goes below ${w.value}.` : `Fires when a ${w.key} reading goes above ${w.value}.`)
      : 'Fires when the server raises an alert.')
    if (w.radio && w.type !== 'alert') out.push(`Only on ${radios.find((x: any) => x.id === w.radio)?.label || w.radio}.`)
    if (w.type === 'message' && w.contains) out.push(`Only when it contains "${w.contains}".`)
    if (w.type === 'message' && w.sender) out.push(`Only from "${w.sender}".`)
    if (w.node) out.push(`Watches ${nodeName(w.radio, w.node)} only.`)
    out.push(t.type === 'reply' ? 'Answers the sender:' : t.type === 'send' ? (t.peer ? `Sends to ${nodeName(t.radio, t.peer)}:` : 'Sends to a private channel:') : t.type === 'alert' ? 'Shows an alert:' : `Notifies ${v.notify.find((n: any) => n.id === t.to)?.name || '?'}:`)
    return out
  }
  async function addArea(e: Event) {
    e.preventDefault()
    const m = area.where.split(/[,\s]+/).filter(Boolean).map(Number)
    if (m.length !== 2 || m.some(isNaN)) return say('Enter the center as latitude, longitude. Example: 46.5, 7.9')
    if (await put({ areas: [...v.areas, { name: area.name, lat: m[0], lon: m[1], radius_m: area.radius_m }] })) area = { name: '', where: '', radius_m: 500 }
  }
  async function addDest(e: Event) { e.preventDefault(); if (await put({ notify: [...v.notify, { name: dest.name, url: dest.url }] })) dest = { name: '', url: '' } }
  const fix = $derived(v?.fix)
  // every list sorts by anything it shows, either way. Rules have no order of their own: every rule that matches fires.
  const ruleSort = sorter<any>('automation-rules', {
    on: { label: 'Enabled', get: (r) => !!r.on, kind: 'flag' },
    name: { label: 'Name', get: (r) => r.name },
    words: { label: 'Description', get: (r) => words(r).join(' ') + ' ' + r.then.text },
  }, 'name')
  const areaSort = sorter<any>('automation-areas', {
    name: { label: 'Name', get: (a) => a.name },
    radius: { label: 'Radius', get: (a) => a.radius_m, kind: 'number' },
    lat: { label: 'Latitude', get: (a) => a.lat, kind: 'number' },
    lon: { label: 'Longitude', get: (a) => a.lon, kind: 'number' },
  }, 'name')
  const notifySort = sorter<any>('automation-notify', { name: { label: 'Name', get: (n) => n.name } }, 'name')
  const logSort = sorter<any>('automation-log', {
    t: { label: 'Time', get: (l) => l.t, kind: 'time' },
    rule: { label: 'Rule', get: (l) => l.rule },
    what: { label: 'What', get: (l) => l.what },
  }, 't')
</script>

<div class="page">
  <h2>Automation</h2>
  {#if !admin}<p class="soft">An administrator sets up automation.</p>
  {:else if !v}<p class="soft">Loading…</p>
  {:else}
    <p class="small soft">Rules that act by themselves. A rule never fires on what MeshFu itself sent or on another feature's commands, answers only the sender directly, and may send only to a private channel or to one node, never onto an open channel. Each rule rests at least a minute after firing; a rule about nodes or messages rests for each node, so each sender is answered, and fires at most 5 times within its rest. While MeshFu is dark nothing is sent.</p>
    <div class="card">
      <div class="row head"><h3 class="grow">{`Rules (${v.rules.length} of ${v.limits.rules})`}</h3>{#if v.rules.length}<SortPick s={ruleSort} />{/if}</div>
      {#each ruleSort.sort(v.rules) as r (r.id)}
        <div class="row line"><label class="row pick" title="Enabled"><input type="checkbox" checked={r.on} onchange={async (e) => { const box = e.currentTarget, on = box.checked; if (!(await put({ rules: v.rules.map((x: any) => (x.id === r.id ? { ...x, on } : x)) }, on ? 'Rule enabled.' : 'Rule disabled.'))) box.checked = r.on }} /></label>
          <div class="grow"><strong translate="no">{r.name}</strong><div class="small soft">{#each words(r) as s}<span>{s}</span>{' '}{/each}<span translate="no">"{r.then.text}"</span></div></div>
          <button onclick={() => open(r)}>Edit</button><button class="danger" onclick={() => { if (confirm(`Delete the rule "${r.name}"?`)) put({ rules: v.rules.filter((x: any) => x.id !== r.id) }, 'Deleted.') }}>Delete</button></div>
      {:else}<p class="soft">No rules yet.</p>{/each}
      {#if !edit}<button class="primary" onclick={() => open()}>New rule</button>
      {:else}
        <form class="rule" onsubmit={saveRule}>
          <label for="rn">Name</label><input id="rn" bind:value={edit.name} maxlength="60" required />
          <label for="rw">When</label>
          <select id="rw" bind:value={edit.when.type} onchange={() => { if (edit.when.type !== 'message' && edit.then.type === 'reply') edit.then.type = 'alert' }}>{#each WHEN as [id, t]}<option value={id}>{t}</option>{/each}</select>
          {#if edit.when.type !== 'alert'}<label for="rr">On radio</label><select id="rr" bind:value={edit.when.radio}><option value="">Any radio</option>{#each radios as r (r.id)}<option value={r.id}>{r.label || r.id}</option>{/each}</select>{/if}
          {#if edit.when.type === 'message'}
            <label for="rh">Message type</label><select id="rh" bind:value={edit.when.where}><option value="any">Any</option><option value="direct">Direct messages only</option><option value="channel">One channel</option></select>
            {#if edit.when.where === 'channel'}<label for="rc">Channel number</label><input id="rc" type="number" min="0" max="255" bind:value={edit.when.channel} />{/if}
            <label for="rt">Containing (optional)</label>
            <div class="match">
              <select bind:value={edit.when.match} aria-label="How the text is matched"><option value="words">Words and phrases</option><option value="text">Exact text</option><option value="regex">Pattern (regular expression)</option></select>
              <input id="rt" bind:value={edit.when.contains} maxlength="200" placeholder={edit.when.match === 'regex' ? '/^CHECK ?IN\\b/' : edit.when.match === 'words' ? 'water food, "need water", help -test' : 'any text'} translate="no" />
            </div>
            <p class="hint">{edit.when.match === 'words' ? 'Every word and "quoted phrase" must be in the message, as whole words, in any order. OR between groups: either will do. -word or -"phrase": must not be there. Capitals are ignored.' : edit.when.match === 'regex' ? 'A regular expression, capitals ignored, between slashes or not. What it captures can be used in the text below: {match} for the whole match, {1}, {2}… for its groups, or a named group by its name.' : 'This exact text, anywhere in the message, capitals ignored.'}</p>
            <div class="trymatch">
              <input bind:value={sample} placeholder="Try it on a sample message" aria-label="Sample message" />
              <button type="button" onclick={tryMatch} disabled={!sample}>Test</button>
            </div>
            {#if tried}<p class="hint" class:bad={tried.error || !tried.matched} role="status">{tried.error ? tried.error : tried.matched ? 'Fires.' + (Object.keys(tried.captures).length ? ' Captured: ' + capOrder(tried.captures).map(([k, x]) => '{' + k + '} = ' + x).join(', ') : '') : 'Does not fire.'}</p>{/if}
            <label for="rs">From a node whose name or identifier contains (optional)</label><input id="rs" bind:value={edit.when.sender} maxlength="80" placeholder="anyone" translate="no" />
          {:else if edit.when.type === 'enter' || edit.when.type === 'leave'}
            <label for="ra">Area</label><select id="ra" bind:value={edit.when.area}>{#each v.areas as a (a.id)}<option value={a.id}>{a.name}</option>{:else}<option value="">Create an area below first</option>{/each}</select>
          {:else if edit.when.type === 'battery'}
            <label for="rb">At or below (%)</label><input id="rb" type="number" min="1" max="99" bind:value={edit.when.below} />
          {:else if edit.when.type === 'reading'}
            <label for="rk">Reading</label><select id="rk" bind:value={edit.when.key}>{#each READINGS as [k, t]}<option value={k}>{t}</option>{/each}{#if !READINGS.some(([k]) => k === edit.when.key)}<option value={edit.when.key} translate="no">{edit.when.key}</option>{/if}</select>
            <label for="rv">Goes</label><select id="rv" bind:value={edit.when.op}><option value="above">above</option><option value="below">below</option></select>
            <label for="rn2">Value</label><input id="rn2" type="number" step="any" bind:value={edit.when.value} style="max-width:10em" />
            {#if !v.granted.some((g: string) => g.startsWith('metrics:read'))}<p class="small">This rule needs the permission to read readings. An administrator can allow it in the Plugin manager.</p>{/if}
          {:else if edit.when.type === 'alert'}
            {#if !v.granted.some((g: string) => g.startsWith('alerts:raise'))}<p class="small">This rule needs the permission to raise alerts, which also lets it see the server's alerts. An administrator can allow it in the Plugin manager.</p>{/if}
          {/if}
          {#if ONE_NODE.includes(edit.when.type)}
            <label for="r1">One node only (optional)</label><select id="r1" bind:value={edit.when.node} translate="no"><option value="">Any node</option>{#each radios as r (r.id)}{#each v.nodes?.[r.id] || [] as n (r.id + n.id)}<option value={n.id}>{n.name}</option>{/each}{/each}</select>
          {/if}
          {#if edit.when.type !== 'message' && edit.when.type !== 'alert' && !edit.when.node}<label for="ro">Which nodes</label><select id="ro" bind:value={edit.when.who}><option value="all">Every node</option><option value="ours">Our own nodes and team members</option></select>{/if}
          <label for="rd">Then</label>
          <select id="rd" bind:value={edit.then.type}>{#each THEN.filter(([id]) => (id !== 'reply' || edit.when.type === 'message') && (id !== 'alert' || edit.when.type !== 'alert')) as [id, t]}<option value={id}>{t}</option>{/each}</select>
          {#if edit.then.type === 'send'}
            <label for="rx">On radio</label><select id="rx" bind:value={edit.then.radio}>{#each radios as r (r.id)}<option value={r.id}>{r.label || r.id}</option>{/each}</select>
            <label for="ry">To</label><select id="ry" bind:value={edit.then.target}><option value="channel">A private channel</option><option value="node">One node</option></select>
            {#if edit.then.target === 'channel'}<label for="rz">Channel</label><select id="rz" bind:value={edit.then.channel} translate="no">{#each privateChannels(edit.then.radio) as c (c.index)}<option value={c.index}>{c.name || 'channel ' + c.index}</option>{:else}<option value={-1}>This radio has no private channel</option>{/each}</select>
            {:else}<label for="rp">Node</label><select id="rp" bind:value={edit.then.peer} translate="no"><option value="">Choose…</option>{#each v.nodes?.[edit.then.radio] || [] as n (n.id)}<option value={n.id}>{n.name}</option>{/each}</select>{/if}
          {:else if edit.then.type === 'notify'}
            <label for="rq">To</label><select id="rq" bind:value={edit.then.to}>{#each v.notify as n (n.id)}<option value={n.id}>{n.name}</option>{:else}<option value="">Add a notification address below first</option>{/each}</select>
          {/if}
          <label for="re">Text</label><input id="re" bind:value={edit.then.text} maxlength="180" required placeholder={'{node} ...'} />
          <p class="small soft"><span>Variables are filled in when the rule fires. For example:</span> <code>{'{node}'}</code> <code>{'{text}'}</code> <code>{'{area}'}</code> <code>{'{value}'}</code> <code>{'{distance}'}</code> <code>{'{time}'}</code><br /><span>The whole list is in Help:</span> <button type="button" class="link" onclick={() => meshfu.open?.({ help: 'variables' })}>All variables</button></p>
          <label for="rf">Rest after firing (seconds, 60 or more)</label><input id="rf" type="number" min="60" max="86400" bind:value={edit.rest_s} style="max-width:10em" />
          <div class="row"><button class="primary">Save rule</button><button type="button" onclick={() => (edit = null)}>Cancel</button></div>
        </form>
      {/if}
    </div>
    <div class="card">
      <div class="row head"><h3 class="grow">Areas</h3>{#if v.areas.length}<SortPick s={areaSort} />{/if}</div>
      {#each areaSort.sort(v.areas) as a (a.id)}
        <div class="row line"><span class="grow"><strong translate="no">{a.name}</strong> <span class="small soft">{`· within ${a.radius_m >= 1000 ? (a.radius_m / 1000).toFixed(1) + ' km' : a.radius_m + ' m'} of ${a.lat.toFixed(4)}, ${a.lon.toFixed(4)}`}</span></span>
          <button class="danger" onclick={() => { if (confirm(`Delete the area "${a.name}"? Rules that use it are disabled.`)) put({ areas: v.areas.filter((x: any) => x.id !== a.id) }, 'Deleted.') }}>Delete</button></div>
      {:else}<p class="soft">No areas yet. An area is a circle; rules can act when a node enters or leaves it.</p>{/each}
      <form class="row wrap" onsubmit={addArea}>
        <input bind:value={area.name} placeholder="Name" maxlength="40" required aria-label="Area name" style="max-width:12em" />
        <input bind:value={area.where} placeholder="Latitude, longitude" required aria-label="Center: latitude, longitude" style="max-width:16em" />
        <select bind:value={area.radius_m} aria-label="Radius" style="width:auto">{#each [100, 250, 500, 1000, 2000, 5000, 10000, 25000] as m}<option value={m}>{m >= 1000 ? m / 1000 + ' km' : m + ' m'}</option>{/each}</select>
        {#if fix}<button type="button" onclick={() => (area.where = fix.lat.toFixed(5) + ', ' + fix.lon.toFixed(5))}>Use the home base</button>{/if}
        <button class="primary">Add area</button></form>
    </div>
    <div class="card">
      <div class="row head"><h3 class="grow">Notifications outside</h3>{#if v.notify.length}<SortPick s={notifySort} />{/if}</div>
      <p class="small soft">One address per place to notify, in the form the Apprise project uses, for example:</p>
      <p class="small soft examples" translate="no"><code>ntfy://topic</code> <code>mailto://user:password@example.com</code> <code>signal://…</code> <code>matrix://…</code></p>
      <p class="small soft">An address can hold a password: it is stored sealed and never shown again.</p>
      {#if !v.apprise}<p class="small"><strong>The apprise package is not installed on this server, so nothing can be sent yet.</strong></p>{/if}
      {#each notifySort.sort(v.notify) as n (n.id)}
        <div class="row line"><span class="grow" translate="no">{n.name}</span>
          <button onclick={async () => { if (await attempt(() => api(`/api/automation/notify/${n.id}/test`, 'POST'))) say('Test notification sent.') }}>Send a test</button>
          <button class="danger" onclick={() => { if (confirm(`Delete "${n.name}"? Rules that notify it are disabled.`)) put({ notify: v.notify.filter((x: any) => x.id !== n.id) }, 'Deleted.') }}>Delete</button></div>
      {:else}<p class="soft">None yet.</p>{/each}
      <form class="row wrap" onsubmit={addDest}><input bind:value={dest.name} placeholder="Name (for example My phone)" maxlength="40" required aria-label="Name" style="max-width:14em" />
        <input bind:value={dest.url} placeholder="service://…" required aria-label="Notification address" autocomplete="off" translate="no" /><button class="primary">Add</button></form>
    </div>
    <div class="card">
      <div class="row head"><h3 class="grow">What the rules did <button class="mini" onclick={load}>Refresh</button></h3>{#if v.log.length}<SortPick s={logSort} />{/if}</div>
      {#each logSort.sort(v.log) as l (l.t + l.rule)}<div class="line small"><span class="soft">{stamp(l.t)}</span> <strong translate="no">{l.rule}</strong>: <span>{l.what}</span></div>{:else}<p class="soft">Nothing yet since the server started.</p>{/each}
    </div>
  {/if}
</div>

<style>
  .link { border: 0; background: none; padding: 0; color: var(--accent); text-decoration: underline; font: inherit; cursor: pointer; }
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; max-width: 52em; }
  .line { padding: 0.35em 0; border-bottom: 1px solid var(--line); } .line button { padding: 0.15em 0.6em; }
  .pick { margin: 0; } .pick input { width: auto; } .wrap { flex-wrap: wrap; }
  .rule { border: 1px solid var(--line); border-radius: 8px; padding: 0.7em; margin-top: 0.6em; display: flex; flex-direction: column; gap: 0.25em; } .rule label { margin: 0.4em 0 0; }
  form { margin-top: 0.6em; } .head h3 { margin: 0 0 0.3em; } .examples { margin: 0.2em 0; } .examples code { margin-right: 0.6em; }
  .match { display: flex; gap: 0.4em; flex-wrap: wrap; } .match select { width: auto; flex: none; } .match input { flex: 1; min-width: 10em; }
  .trymatch { display: flex; gap: 0.4em; } .trymatch input { flex: 1; min-width: 0; } .hint { margin: 0.2em 0 0.4em; font-size: 0.85em; color: var(--soft, #667); } .hint.bad { color: var(--bad, #b00); }
</style>
