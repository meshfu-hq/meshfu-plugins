<script lang="ts">
  // The Drones plugin's pane: drones heard nearby by their Remote ID; one vehicle's MAVLink telemetry; and the control
  // framework, through which one named pilot passes a few commands to that vehicle. Three parts, each with its own
  // switch, all disabled at first. (a plugin: it reaches MeshFu only through `meshfu`, the page interface, version 2)
  import { onMount } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import Hint from '../../lib/Hint.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const say = (t: string) => meshfu.say(t)
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  const agoPlain = (t: number) => { const s = Date.now() / 1000 - t; return s < 60 ? 'just now' : s < 3600 ? `${Math.floor(s / 60)} min ago` : s < 172800 ? `${Math.floor(s / 3600)} h ago` : `${Math.floor(s / 86400)} d ago` }
  const ago = (t: number) => (meshfu.format?.ago ? meshfu.format.ago(t) : agoPlain(t))
  const clock = (t: number) => (meshfu.format?.clock ? meshfu.format.clock(t) : new Date(t * 1000).toLocaleTimeString())
  const role = $derived(meshfu.me().role), admin = $derived(role === 'admin'), operator = $derived(admin || role === 'operator')

  // numbers as the page says them: meters with feet beside them, meters per second with miles per hour
  const num = (x: number, digits = 1) => x.toFixed(digits).replace(/\.0+$/, '').replace(/(\.\d*?)0+$/, '$1')
  const meters = (x: number | null | undefined) => (x == null ? '' : `${Math.round(x)} m (${Math.round(x * 3.28084)} ft)`)
  const speed = (x: number | null | undefined) => (x == null ? '' : `${num(x, 2)} m/s (${Math.round(x * 2.236936)} mph)`)
  const degrees = (x: number | null | undefined) => (x == null ? '' : `${Math.round(x) % 360}°`)
  const place = (lat: number | null, lon: number | null) => (lat == null || lon == null ? '' : `${lat.toFixed(6)}, ${lon.toFixed(6)}`)
  // a word from the server's tables (a kind of vehicle or aircraft, a status, a GPS fix, a severity) shown on its own, as a
  // label with a capital letter: each is then a whole text that the page's translator can look up
  const label = (s: string | null | undefined) => (s ? s[0].toUpperCase() + s.slice(1) : '')

  let v = $state<any>(null), log = $state<any[]>([]), busy = $state(false)
  let fr = $state<any>(null), fm = $state<any>(null), fc = $state<any>(null)      // the three settings forms
  let newKey = $state(''), removing = $state(false)
  let typed = $state(''), height = $state<any>(20), lat = $state(''), lon = $state(''), last = $state(''), lastOk = $state(false)

  function take(view: any, form = false) {
    v = view
    if (form || !fr) {
      const c = view.conf
      fr = { rid_on: c.rid_on, rid_affiliation: c.rid_affiliation }
      fm = { mav_on: c.mav_on, mav_host: c.mav_host ?? '', mav_port: c.mav_port ?? 5760, name: c.name, gcs_sysid: c.gcs_sysid ?? 255 }
      fc = { control_on: c.control_on, pilot: c.pilot, battery_min: c.battery_min, fence_radius_m: c.fence_radius_m, fence_height_m: c.fence_height_m }
    }
  }
  async function load(form = false) { const out = await attempt(() => api('/api/tak-drones')); if (out) take(out, form) }
  async function loadLog() { const out = await attempt(() => api('/api/tak-drones/log?limit=300')); if (out) log = out.log }
  onMount(() => {
    load(true); loadLog()
    let wait: any, n = 0
    const offChanged = meshfu.on?.('changed', () => { clearTimeout(wait); wait = setTimeout(() => { load(); loadLog() }, 300) })
    const offGranted = meshfu.on?.('granted', () => load())
    // the vehicle's state changes by the second while its link is enabled; otherwise every 20 seconds is enough
    const timer = setInterval(() => { n++; if (document.visibilityState === 'visible' && (v?.conf.mav_on || n % 10 === 0)) load() }, 2000)
    return () => { clearInterval(timer); clearTimeout(wait); if (typeof offChanged === 'function') offChanged(); if (typeof offGranted === 'function') offGranted() }
  })
  async function change(body: object, done = 'Saved.') {
    busy = true
    const out = await attempt(() => api('/api/tak-drones', 'PUT', body))
    busy = false
    if (out) { take(out, true); say(done) }
  }
  const whole = (x: any) => Math.round(Number(x))
  const saveRid = () => change({ rid_on: !!fr.rid_on, rid_affiliation: fr.rid_affiliation })
  const saveMav = () => change({ mav_on: !!fm.mav_on, mav_host: String(fm.mav_host || '').trim(), mav_port: whole(fm.mav_port), name: String(fm.name || ''), gcs_sysid: whole(fm.gcs_sysid) })
  const saveControl = () => change({ control_on: !!fc.control_on, pilot: String(fc.pilot || '').trim(), battery_min: whole(fc.battery_min), fence_radius_m: whole(fc.fence_radius_m), fence_height_m: whole(fc.fence_height_m) })

  // ---- Remote ID: the receivers' key, shown once; the drones heard
  async function makeKey() {
    busy = true
    const out = await attempt(() => api('/api/tak-drones/remoteid/key', 'POST', {}))
    busy = false
    if (out) { newKey = out.new_key; removing = false; take(out); say('A new key was made. Copy it now: it is not shown again.') }
  }
  async function removeKey() {
    busy = true
    const out = await attempt(() => api('/api/tak-drones/remoteid/key', 'DELETE'))
    busy = false
    if (out) { newKey = ''; removing = false; take(out); say('The key was removed. No receiver can post until a new key is made.') }
  }
  async function copyKey() { try { await navigator.clipboard.writeText(newKey); say('Copied.') } catch { say('Select the key and copy it.') } }
  async function forget() { busy = true; const out = await attempt(() => api('/api/tak-drones/remoteid/clear', 'POST', {})); busy = false; if (out) { take(out); say('The drones heard were forgotten and taken off the TAK maps.') } }
  const ingestUrl = $derived(v ? (typeof location !== 'undefined' ? location.origin : '') + v.rid.path : '')

  const DRONE_STATE: Record<string, string> = { shown: 'Yes', stale: 'No: not heard for a minute', no_position: 'No: position not known', off: 'No: Remote ID is disabled', dark: 'No: MeshFu is dark' }
  const heardBy = (r: any) => [r.transport, r.receiver].filter(Boolean).join(', ')
  const transport = (r: any) => (r.transport === 'a receiver' ? 'Other' : label(r.transport))      // "a receiver": the word remoteid.py has for transport "other"
  const sDrones = sorter<any>('tak-drones-heard', {
    name: { label: 'Name', get: (r: any) => r.name },
    id: { label: 'ID', get: (r: any) => r.id },
    kind: { label: 'Kind', get: (r: any) => label(r.kind) },
    status: { label: 'Status', get: (r: any) => label(r.status) },
    height: { label: 'Height', get: (r: any) => r.height, kind: 'number' as const },
    speed: { label: 'Speed', get: (r: any) => r.speed, kind: 'number' as const },
    operator_id: { label: 'Operator ID', get: (r: any) => r.operator_id },
    heard: { label: 'Heard over', get: heardBy },
    rssi: { label: 'Signal', get: (r: any) => r.rssi, kind: 'number' as const },
    last: { label: 'Last heard', get: (r: any) => r.last, kind: 'time' as const },
    state: { label: 'On TAK maps', get: (r: any) => DRONE_STATE[r.state] || r.state },
  }, 'last')
  const drones = $derived(sDrones.sort(v?.rid.rows || []))

  // ---- the vehicle
  const linkLines = $derived.by((): string[] => {
    if (!v) return []
    const k = v.vehicle.link, st = v.vehicle.state
    if (k === 'off') return [v.conf.mav_on ? 'The telemetry link is starting.' : 'The telemetry link is disabled.']
    if (k === 'dark') return ['MeshFu is dark: the link to the vehicle is closed.']
    if (k === 'not_allowed') return ['This plugin is not allowed to connect to that address.']
    if (k === 'connecting') return ['Connecting to the vehicle.']
    if (k === 'lost') return ['The link to the vehicle is lost.']
    if (!st) return ['Connected.', 'Waiting for the vehicle’s heartbeat.']
    return st.fresh ? ['Connected.', `Last heartbeat from the vehicle: ${ago(st.heartbeat)}.`] : ['Connected, but no heartbeat from the vehicle in the last 3 seconds.']
  })
  // a text of several whole sentences (a refusal from the server), one element each
  const sentences = (text: string) => String(text || '').split(/(?<=[.!?])\s+(?=[A-Z])/)
  const st = $derived(v?.vehicle.state || null)
  // where the camera looks, as one whole sentence for each case
  const camLine = (c: any) => {
    if (!c || c.azimuth == null) return c?.hfov != null ? `Field of view ${Math.round(c.hfov)}°; direction not reported.` : 'Not reported.'
    const az = degrees(c.azimuth), fov = c.hfov != null ? Math.round(c.hfov) : null, el = c.elevation == null ? null : Math.round(c.elevation)
    if (el == null) return fov == null ? `Looks toward ${az}.` : `Looks toward ${az}, field of view ${fov}°.`
    if (el < 0) return fov == null ? `Looks toward ${az}, ${-el}° down.` : `Looks toward ${az}, ${-el}° down, field of view ${fov}°.`
    return fov == null ? `Looks toward ${az}, ${el}° up.` : `Looks toward ${az}, ${el}° up, field of view ${fov}°.`
  }
  const sTexts = sorter<any>('tak-drones-texts', { t: { label: 'Time', get: (x: any) => x.t, kind: 'time' as const }, severity: { label: 'Severity', get: (x: any) => label(x.severity) }, text: { label: 'Message', get: (x: any) => x.text } }, 't')
  const sVideo = sorter<any>('tak-drones-video', { name: { label: 'Stream', get: (x: any) => x.name }, uri: { label: 'Address', get: (x: any) => x.uri } }, 'name')

  // ---- control
  const CHECK: Record<string, string> = { heartbeat: 'Link and heartbeat', fix: '3D position fix', home: 'Home position', battery: 'Battery', failsafe: 'Link-loss failsafe',
    fence: 'Fence set', inside: 'Inside the fence', name: 'Vehicle name', disarmed: 'Disarmed' }
  const sChecks = sorter<any>('tak-drones-checks', {
    n: { label: 'Order', get: (x: any) => x.n, kind: 'order' as const },
    what: { label: 'Check', get: (x: any) => CHECK[x.key] || x.key },
    ok: { label: 'Passed', get: (x: any) => x.ok, kind: 'flag' as const },
    line: { label: 'What is missing', get: (x: any) => (x.ok ? '' : x.line) },
  }, 'n')
  const checks = $derived(sChecks.sort((v?.control.checks || []).map((x: any, n: number) => ({ ...x, n }))))
  const ready = $derived(!!v && v.control.checks.every((x: any) => x.ok))
  const pilot = $derived(!!v?.me.pilot && !!v?.control.active)
  const fence = $derived(v?.control.fence || null)

  async function send(command: string, body: object = {}) {
    busy = true
    try {
      const out = await api('/api/tak-drones/command', 'POST', { command, ...body })
      last = out.result; lastOk = !!out.ok
      say(out.result)
      if (out.view) take(out.view)
    } catch (e: any) {
      last = e?.message || String(e); lastOk = false
      say(last)
    }
    busy = false
    loadLog()
  }
  function theHeight(): number | null {
    const h = parseFloat(String(height))
    if (!isFinite(h)) { say('Enter a height in meters.'); return null }
    return h
  }
  const arm = () => { send('arm', { name: typed }); typed = '' }
  const takeoff = () => { const h = theHeight(); if (h != null) send('takeoff', { height: h }) }
  const newHeight = () => { const h = theHeight(); if (h != null) send('height', { height: h }) }
  function goto() {
    const la = parseFloat(lat), lo = parseFloat(lon), h = theHeight()
    if (h == null) return
    if (!isFinite(la) || !isFinite(lo) || Math.abs(la) > 90 || Math.abs(lo) > 180) { say('Enter a latitude from -90 to 90 and a longitude from -180 to 180.'); return }
    send('goto', { lat: la, lon: lo, height: h })
  }
  async function readAgain() { busy = true; const out = await attempt(() => api('/api/tak-drones/failsafe/read', 'POST', {})); busy = false; if (out) { take(out); say('The vehicle is asked for its failsafe settings again.') } }

  // what became of a command, as one word; the log's own line is shown under it as it was kept
  const RESULT: Record<string, string> = { refused: 'Refused', sent: 'Sent', done: 'Accepted', not_sent: 'Not sent', lost: 'Link lost', no_answer: 'No answer',
    not_accepted: 'Not accepted', failed: 'Failed' }
  const resultWord = (r: any) => RESULT[r.stage] || (r.ok ? 'Accepted' : 'Failed')
  const sLog = sorter<any>('tak-drones-log', {
    t: { label: 'Time', get: (r: any) => r.t, kind: 'time' as const },
    who: { label: 'Who', get: (r: any) => r.who },
    what: { label: 'Command', get: (r: any) => r.what },
    ok: { label: 'Carried out', get: (r: any) => r.ok, kind: 'flag' as const },
    result: { label: 'Result', get: resultWord },
  }, 't')
  const logRows = $derived(sLog.sort(log))
</script>

<div class="page">
  <h2>Drones</h2>
  <p class="small soft">Shows drones heard nearby by their Remote ID, and your own vehicle from its MAVLink telemetry, on the maps of the TAK devices connected to this server. One named pilot can send a few commands to that vehicle. Each of the three parts is enabled separately and starts disabled.</p>
  <p class="notice"><span>The person flying is responsible for following the aviation rules where they fly.</span> <span>This plugin was written without access to a drone, a Remote ID receiver or a vehicle.</span></p>
  {#if !v || !fr}<p class="soft">Loading…</p>
  {:else}
    {#if v.dark}<p class="note">MeshFu is dark: nothing is taken in, shown or sent.</p>{/if}

    <!-- ================================================================ Remote ID -->
    <div class="card">
      <h3>Drones heard nearby (Remote ID)</h3>
      <p class="small soft">Drones must broadcast their Remote ID. MeshFu has no receiver of its own: a receiver you connect posts what it hears to this server, with a key made here. Each drone heard becomes a marker on the TAK maps.</p>
      {#if admin}
        <label class="tick"><input type="checkbox" bind:checked={fr.rid_on} /> <span>Enable Remote ID</span></label>
        <div class="grid">
          <label>Show drones heard as<Hint text="What a drone says about itself is not verified, so its marker is never friendly and never hostile." />
            <select bind:value={fr.rid_affiliation}><option value="unknown">Unknown</option><option value="neutral">Neutral</option></select></label>
        </div>
        <div class="row wrap gap"><button class="primary" onclick={saveRid} disabled={busy}>Save</button></div>
      {:else}<p class="small soft">{v.conf.rid_on ? 'Remote ID is enabled. Only administrators change these settings.' : 'Remote ID is disabled. Only administrators change these settings.'}</p>{/if}

      {#if admin}
        <h4>The receivers’ key</h4>
        {#if !v.allowed.public}
          <p class="note small"><span>A receiver does not sign in, so this plugin needs the permission to show pages to visitors who are not signed in.</span>{#if meshfu.open} <button class="link" onclick={() => meshfu.open({ permissions: true })}>Permissions…</button>{/if}</p>
        {:else if !v.allowed.ingest}
          <p class="note small">The permission was given after the plugin started. Disable and enable the plugin again so that receivers can post.</p>
        {/if}
        {#if newKey}
          <p class="small"><span>This is the new key.</span> <span>It is shown only now: copy it into the receiver’s settings.</span></p>
          <div class="row wrap gap"><input class="key" readonly value={newKey} aria-label="The new key" onfocus={(e) => e.currentTarget.select()} translate="no" /><button onclick={copyKey}>Copy</button></div>
        {:else}
          <p class="small soft">{v.rid.key ? 'A key is set. It is kept sealed and is not shown again.' : 'No key is set: no receiver can post.'}</p>
        {/if}
        <div class="row wrap gap">
          <button onclick={makeKey} disabled={busy}>{v.rid.key ? 'Make a new key' : 'Make a key'}</button>
          {#if v.rid.key && !removing}<button onclick={() => (removing = true)} disabled={busy}>Remove the key</button>{/if}
          {#if removing}<span class="small">Remove the key? No receiver can post until a new key is made.</span><button class="danger" onclick={removeKey} disabled={busy}>Remove</button><button onclick={() => (removing = false)}>Cancel</button>{/if}
        </div>
        <details class="small">
          <summary>How a receiver posts what it hears</summary>
          <p>A receiver posts JSON to this address, with the key in the header X-Drones-Key:</p>
          <p class="mono" translate="no">{ingestUrl}</p>
          <p>Each report has a source (the transmitter’s address as the receiver saw it) and raw (one Open Drone ID message or message pack, as hexadecimal), or the same already decoded as fields.</p>
          <pre class="mono" translate="no">{'{"source": "aa:bb:cc:00:00:01", "transport": "bt4", "rssi": -70, "raw": "0012…"}'}</pre>
          <p>A post carries one report, a list of up to 50, or one report on each line. The fields are listed at the top of the plugin’s file server/remoteid.py.</p>
          <p>A receiver on a serial port is not read by this plugin directly: a small program on the computer it is plugged into can post what it prints.</p>
        </details>
      {/if}

      <div class="row wrap gap head">
        <h4 class="grow">Drones heard</h4>
        {#if operator && v.rid.rows.length}<button onclick={forget} disabled={busy}>Forget the drones heard</button>{/if}
      </div>
      <p class="small soft">{#if v.rid.rows.length}<span>{`${v.rid.shown} of ${v.rid.rows.length} on the TAK maps.`}</span> <span>A marker goes stale a minute after the drone’s last message.</span>{:else}<span>{v.conf.rid_on ? 'No drone has been heard yet.' : 'Remote ID is disabled.'}</span>{/if}</p>
      {#if v.rid.counts.over}<p class="note small">{v.rid.counts.over === 1 ? `1 drone was not listed because the list was full (${v.rid.most}).` : `${v.rid.counts.over} drones were not listed because the list was full (${v.rid.most}).`}</p>{/if}
      {#if v.rid.rows.length}
        <div class="narrow"><SortPick s={sDrones} /></div>
        <div class="scroll"><table class="small">
          <thead><tr><SortTh s={sDrones} key="name" /><SortTh s={sDrones} key="id" /><SortTh s={sDrones} key="kind" /><SortTh s={sDrones} key="status" /><SortTh s={sDrones} key="height" /><SortTh s={sDrones} key="speed" /><SortTh s={sDrones} key="operator_id" /><SortTh s={sDrones} key="heard" /><SortTh s={sDrones} key="rssi" /><SortTh s={sDrones} key="last" /><SortTh s={sDrones} key="state" /></tr></thead>
          <tbody>{#each drones as r (r.key)}
            <tr>
              <td class="strong" translate="no">{r.name}</td>
              <td class:none={!r.id}><span class="lab">ID</span><span translate="no">{r.id}</span>{#if r.id_type}<span class="soft">{' · '}</span><span class="soft">{label(r.id_type)}</span>{/if}</td>
              <td class:none={!r.kind}><span class="lab">Kind</span><span>{label(r.kind)}</span></td>
              <td class:none={!r.status}><span class="lab">Status</span><span>{label(r.status)}</span></td>
              <td class:none={r.height == null}><span class="lab">Height</span>{meters(r.height)}</td>
              <td class:none={r.speed == null}><span class="lab">Speed</span>{speed(r.speed)}</td>
              <td class:none={!r.operator_id}><span class="lab">Operator ID</span><span translate="no">{r.operator_id}</span></td>
              <td class:none={!heardBy(r)}><span class="lab">Heard over</span>{#if r.transport}<span>{transport(r)}</span>{/if}{#if r.transport && r.receiver}<span>{', '}</span>{/if}{#if r.receiver}<span translate="no">{r.receiver}</span>{/if}</td>
              <td class:none={r.rssi == null}><span class="lab">Signal</span>{r.rssi == null ? '' : `${r.rssi} dBm`}</td>
              <td><span class="lab">Last heard</span><span class="soft">{ago(r.last)}</span></td>
              <td><span class="lab">On TAK maps</span><span class:yes={r.state === 'shown'}>{DRONE_STATE[r.state] || r.state}</span></td>
            </tr>
          {/each}</tbody>
        </table></div>
      {/if}
    </div>

    <!-- ================================================================ the vehicle -->
    <div class="card">
      <h3>Your vehicle (MAVLink telemetry)</h3>
      <p class="small soft">MeshFu connects to the one telemetry address entered here and reads the vehicle’s position and state. While control is disabled it sends the vehicle nothing.</p>
      {#if admin}
        <label class="tick"><input type="checkbox" bind:checked={fm.mav_on} /> <span>Enable the telemetry link</span></label>
        <div class="grid">
          <label>Telemetry address<Hint text="The host name or IP address where the vehicle’s MAVLink telemetry is offered over TCP: a telemetry radio’s bridge, a companion computer or a simulator. This machine or your local network only." />
            <input bind:value={fm.mav_host} placeholder="192.0.2.10" autocomplete="off" spellcheck="false" translate="no" /></label>
          <label>Port<Hint text="Many setups offer MAVLink over TCP on port 5760." />
            <input type="number" min="1" max="65535" step="1" bind:value={fm.mav_port} /></label>
          <label>Vehicle name<Hint text="The name on the TAK maps. The pilot types it to arm the vehicle." />
            <input bind:value={fm.name} maxlength="40" placeholder="Kestrel" /></label>
          <label>MeshFu’s system ID<Hint text="The MAVLink system ID MeshFu uses while control is enabled. Ground stations usually use 255. The vehicle's link-loss failsafe watches for one ground station ID, which must be this one." />
            <input type="number" min="1" max="255" step="1" bind:value={fm.gcs_sysid} /></label>
        </div>
        <div class="row wrap gap"><button class="primary" onclick={saveMav} disabled={busy}>Save</button></div>
        {#if !v.allowed.connect}<p class="note small"><span>This plugin is not allowed to connect to the vehicle’s address.</span>{#if meshfu.open} <button class="link" onclick={() => meshfu.open({ permissions: true })}>Permissions…</button>{/if}</p>{/if}
      {:else}<p class="small soft">{v.conf.mav_on ? 'The telemetry link is enabled. Only administrators change these settings.' : 'The telemetry link is disabled. Only administrators change these settings.'}</p>{/if}

      <h4>State</h4>
      <p class:bad={v.vehicle.link === 'lost' || v.vehicle.link === 'not_allowed'}>{#each linkLines as line, i (i)}{#if i}{' '}{/if}<span>{line}</span>{/each}</p>
      {#if v.vehicle.note}<p class="note small" translate="no">{v.vehicle.note}</p>{/if}
      {#if v.vehicle.link === 'lost'}
        <p class="small">Nothing was kept to send, and nothing is sent again when the link comes back.</p>
        {#if !v.vehicle.loss_alerts}<p class="note small">A lost link is not raised as an alert yet. An administrator allows it in the Plugin manager (Drones, Permissions).</p>{/if}
        {#if v.vehicle.lost_failsafe.length}<p class="note small">{#each v.vehicle.lost_failsafe as line, i (i)}{#if i}{' '}{/if}<span>{line}</span>{/each}</p>{/if}
      {/if}
      {#if st}
        <dl class="facts">
          <dt>Vehicle</dt><dd>{label(st.kind) || 'Not reported'}</dd>
          <dt>Autopilot</dt><dd>{st.family ? st.autopilot : 'Unknown'}</dd>
          <dt>Flight mode</dt><dd translate="no">{st.mode}</dd>
          <dt>Armed</dt><dd class:bad={st.armed}>{st.armed ? 'Armed' : 'Disarmed'}</dd>
          <dt>On the ground</dt><dd>{st.landed === 'on the ground' ? 'Yes' : st.landed === 'in the air' ? 'No: in the air' : st.landed === 'taking off' ? 'Taking off' : st.landed === 'landing' ? 'Landing' : 'Not reported'}</dd>
          <dt>Position</dt><dd translate="no">{place(st.lat, st.lon) || '—'}</dd>
          <dt>Height above home</dt><dd>{meters(st.height) || '—'}</dd>
          <dt>Speed</dt><dd>{speed(st.speed) || '—'}</dd>
          <dt>Heading</dt><dd>{degrees(st.heading) || '—'}</dd>
          <dt>Battery</dt><dd>{st.battery == null ? 'Not reported' : `${st.battery} %${st.voltage ? `, ${st.voltage.toFixed(1)} V` : ''}`}</dd>
          <dt>GPS</dt><dd>{#if st.fix}<span>{label(st.fix)}</span>{#if st.satellites != null}<span>{`, ${st.satellites} satellites`}</span>{/if}{:else}<span>Not reported</span>{/if}</dd>
          <dt>Home position</dt><dd>{st.home ? (st.from_home != null ? `${meters(st.from_home)} away` : 'Known') : 'Not reported'}</dd>
          <dt>Camera</dt><dd>{camLine(st.camera)}</dd>
          <dt>On TAK maps</dt><dd>{v.vehicle.on_map.includes('vehicle') ? 'Yes' : 'No'}</dd>
        </dl>
        {#if st.others}<p class="note small">More than one vehicle is heard on this link. The first one heard is shown, and no command is sent while there are more.</p>{/if}
        {#if st.signed}<p class="small soft">The vehicle signs its messages. MeshFu does not check the signatures.</p>{/if}
        <p class="small soft">{st.rotary ? `It is shown to TAK devices as a friendly rotary-wing drone (type ${st.type}).` : `It is shown to TAK devices as a friendly vehicle (type ${st.type}).`}</p>

        <h4>Video</h4>
        {#if !st.video.length}<p class="small soft">The vehicle has not reported a video stream.</p>
        {:else}
          <p class="small soft">MeshFu does not relay video. Open the address in a video player on a device that can reach the vehicle’s network.</p>
          <div class="narrow"><SortPick s={sVideo} /></div>
          <div class="scroll"><table class="small">
            <thead><tr><SortTh s={sVideo} key="name" /><SortTh s={sVideo} key="uri" /></tr></thead>
            <tbody>{#each sVideo.sort(st.video) as s, i (i)}
              <tr><td translate="no">{s.name}</td><td><span class="lab">Address</span>{#if s.hidden}<span class="soft">Only operators and administrators see the address.</span>{:else}<span class="mono" translate="no">{s.uri}</span>{/if}</td></tr>
            {/each}</tbody>
          </table></div>
        {/if}

        {#if st.texts.length}
          <h4>Messages from the vehicle</h4>
          <div class="narrow"><SortPick s={sTexts} /></div>
          <div class="scroll"><table class="small">
            <thead><tr><SortTh s={sTexts} key="t" /><SortTh s={sTexts} key="severity" /><SortTh s={sTexts} key="text" /></tr></thead>
            <tbody>{#each sTexts.sort(st.texts) as x, i (i)}
              <tr><td class="soft">{clock(x.t)}</td><td><span class="lab">Severity</span><span>{label(x.severity)}</span></td><td class="wide" translate="no">{x.text}</td></tr>
            {/each}</tbody>
          </table></div>
        {/if}
      {/if}
    </div>

    <!-- ================================================================ control -->
    <div class="card">
      <h3>Control</h3>
      <p class="small soft">One pilot, a MeshFu account, can send a few commands to the vehicle. The vehicle’s own autopilot carries each one out. Control works only over the vehicle’s own direct link, never over a mesh radio.</p>
      {#if admin}
        <label class="tick"><input type="checkbox" bind:checked={fc.control_on} /> <span>Enable control</span></label>
        <div class="grid">
          <label>Pilot<Hint text="The name of one MeshFu account, exactly as used to sign in. It needs the operator or administrator role. Only that person, signed in with their own password, can send a command: everyone else, administrators included, sees the state only." />
            <input bind:value={fc.pilot} maxlength="64" autocomplete="off" spellcheck="false" translate="no" /></label>
          <label>Battery needed to arm (%)<Hint text="The vehicle is armed only when its battery is above this level." />
            <input type="number" min="10" max="95" step="1" bind:value={fc.battery_min} /></label>
          <label>Fence radius (m)<Hint text="How far from home a command may send the vehicle: 10 to 5000 meters. Without a fence, arming is refused." />
            <input type="number" min="0" max="5000" step="1" bind:value={fc.fence_radius_m} /></label>
          <label>Maximum height (m)<Hint text="The maximum height above home that a command may send the vehicle to: 5 to 500 meters." />
            <input type="number" min="0" max="500" step="1" bind:value={fc.fence_height_m} /></label>
        </div>
        <p class="small soft">This page enforces the fence: a command that would go outside it is not sent. Set the vehicle's own fence as well, with its own setup program.</p>
        <div class="row wrap gap"><button class="primary" onclick={saveControl} disabled={busy}>Save</button></div>
      {/if}

      <p>{#if !v.conf.control_on}<span>Control is disabled.</span>
        {:else if !v.control.active}<span>Control is enabled, but the telemetry link is disabled: no command can be sent.</span>
        {:else if pilot}<span>You are the pilot: only you can send commands to this vehicle.</span>
        {:else}<span>{`The pilot is ${v.conf.pilot}.`}</span> <span>Only the pilot can send commands. You see the state only.</span>{/if}</p>
      {#if fence}<p class="small soft">{`The fence: ${meters(fence.radius)} around home, up to ${meters(fence.height)} above home.`}</p>{/if}

      <h4>Link-loss failsafe</h4>
      <p class:bad={v.control.failsafe.state === 'disabled' || v.control.failsafe.state === 'mismatch'}>{#each v.control.failsafe.lines as line, i (i)}{#if i}{' '}{/if}<span>{line}</span>{/each}</p>
      {#if Object.keys(v.control.failsafe.read || {}).length}<p class="small soft" translate="no">{Object.entries(v.control.failsafe.read).map(([k, x]) => `${k} = ${x}`).join(', ')}</p>{/if}
      <p class="small soft">When the link is lost, MeshFu keeps nothing to send. The vehicle does what its own failsafe is set to do.</p>
      {#if operator && v.control.active}<button onclick={readAgain} disabled={busy}>Read the failsafe settings again</button>{/if}

      <h4>Before arming</h4>
      <p class="small soft">{ready ? 'All checks pass.' : 'Arming is refused until all checks pass.'}</p>
      <div class="narrow"><SortPick s={sChecks} /></div>
      <div class="scroll"><table class="small">
        <thead><tr><SortTh s={sChecks} key="n" label="#" /><SortTh s={sChecks} key="what" /><SortTh s={sChecks} key="ok" /><SortTh s={sChecks} key="line" /></tr></thead>
        <tbody>{#each checks as x (x.key)}
          <tr><td class="soft num">{x.n + 1}</td><td class="strong num">{CHECK[x.key] || x.key}</td><td><span class="lab">Passed</span><span class:yes={x.ok} class:bad={!x.ok}>{x.ok ? 'Yes' : 'No'}</span></td>
            <td class="wide" class:none={x.ok}>{#if !x.ok}{#each x.lines as line, i (i)}{#if i}{' '}{/if}<span>{line}</span>{/each}{/if}</td></tr>
        {/each}</tbody>
      </table></div>

      <h4>Commands</h4>
      <p class="small soft">Every command is checked again at the moment it is sent, sent once, and written to the log.</p>
      {#if !pilot}<p class="small soft">{v.control.active ? 'Only the pilot can use these commands.' : 'Commands can be sent when control and the telemetry link are enabled.'}</p>{/if}
      <fieldset class="cmds" disabled={!pilot || busy}>
        <div class="row wrap gap">
          <label class="row inline">Height (m) <input type="number" min={v.control.min_height} max={fence?.height || 500} step="1" bind:value={height} style="width:6em" /></label>
          <span class="small soft">{`Heights are above home, from ${v.control.min_height} m to the fence's maximum height.`}</span>
        </div>
        <div class="row wrap gap">
          <input bind:value={typed} placeholder="The vehicle’s name, to arm it" aria-label="Type the vehicle’s name to arm it" autocomplete="off" spellcheck="false" style="width:20em" />
          <button class="danger" onclick={arm} disabled={!typed.trim()}>Arm</button>
          <button onclick={takeoff}>Take off</button>
        </div>
        <div class="row wrap gap">
          <button onclick={() => send('hold')}>Hold position</button>
          <button onclick={() => send('rtl')}>Return to launch</button>
          <button onclick={() => send('land')}>Land</button>
          <button onclick={newHeight}>Change height</button>
        </div>
        <div class="row wrap gap">
          <label class="row inline">Latitude <input bind:value={lat} inputmode="decimal" placeholder="44.5" style="width:7em" /></label>
          <label class="row inline">Longitude <input bind:value={lon} inputmode="decimal" placeholder="-72.5" style="width:7em" /></label>
          <button onclick={goto}>Go to the point</button>
        </div>
        <div class="row wrap gap">
          <button onclick={() => send('disarm')}>Disarm</button>
          <span class="small soft">Disarming is sent only when the vehicle reports that it is on the ground.</span>
        </div>
      </fieldset>
      {#if last}<p class="note small" class:bad={!lastOk}>{#each sentences(last) as line, i (i)}{#if i}{' '}{/if}<span>{line}</span>{/each}</p>{/if}
      <p class="small soft">Not offered: payloads (servos, relays, grippers), changing the vehicle’s settings, missions, turning off a failsafe or a fence, flying by stick or speed, and stopping the motors in the air.</p>

      <h4>Command log</h4>
      <p class="small soft">Every command and the vehicle’s answer, kept in this plugin’s database. Nothing in it can be changed or removed.</p>
      {#if !logRows.length}<p class="small soft">No command has been sent.</p>
      {:else}
        <div class="narrow"><SortPick s={sLog} /></div>
        <div class="scroll"><table class="small">
          <thead><tr><SortTh s={sLog} key="t" /><SortTh s={sLog} key="who" /><SortTh s={sLog} key="what" /><SortTh s={sLog} key="ok" /><SortTh s={sLog} key="result" /></tr></thead>
          <tbody>{#each logRows as r (r.n)}
            <tr>
              <td class="soft">{clock(r.t)}</td>
              <td><span class="lab">Who</span><span translate="no">{r.who}</span></td>
              <td class="strong">{r.what}</td>
              <td><span class="lab">Carried out</span><span class:yes={r.ok} class:bad={!r.ok}>{r.ok ? 'Yes' : 'No'}</span></td>
              <td class="wide"><span class="lab">Result</span><span class="strong" class:yes={r.ok} class:bad={!r.ok}>{resultWord(r)}</span>
                <div class="record soft" translate="no">{r.result}{#if r.steps.length > 1}<ul class="steps">{#each r.steps as s, i (i)}<li><span>{clock(s.t)}</span> <span>{s.result}</span></li>{/each}</ul>{/if}</div></td>
            </tr>
          {/each}</tbody>
        </table></div>
      {/if}
    </div>
  {/if}
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; min-width: 0; max-width: 70em; color: var(--ink); }
  .wrap { flex-wrap: wrap; } .gap { gap: 0.5em; margin: 0.5em 0; align-items: center; } .grow { flex: 1; } .head { margin-top: 1em; } .head h4 { margin: 0; }
  h4 { margin: 0.9em 0 0.3em; font-size: 1em; }
  .notice { margin: 0; padding: 0.5em 0.7em; border: 1px solid var(--line); border-left: 4px solid var(--bad); background: var(--panel); color: var(--ink); }
  .note { margin: 0.3em 0; padding: 0.4em 0.6em; border-left: 3px solid var(--accent); background: var(--bg); color: var(--ink); }
  .tick { display: inline-flex; gap: 0.35em; align-items: center; margin: 0; color: var(--ink); } .tick input { width: auto; margin: 0; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 14em), 1fr)); gap: 0.6em 1em; margin-top: 0.6em; }
  .grid label { display: flex; flex-wrap: wrap; align-items: center; margin: 0; min-width: 0; } .grid select, .grid input { width: 100%; min-width: 0; margin-top: 0.2em; }
  select, input { max-width: 100%; min-width: 0; }
  .inline { margin: 0; gap: 0.4em; align-items: center; display: inline-flex; flex-wrap: wrap; }
  .key { flex: 1; min-width: 0; width: 22em; font-family: monospace; }
  .mono { font-family: monospace; overflow-wrap: anywhere; white-space: pre-wrap; }
  pre.mono { margin: 0.3em 0; padding: 0.4em 0.6em; background: var(--bg); border: 1px solid var(--line); border-radius: 6px; color: var(--ink); }
  details { margin-top: 0.6em; } details p { margin: 0.3em 0; }
  .facts { display: grid; grid-template-columns: max-content 1fr; gap: 0.2em 1em; margin: 0.4em 0; }
  .facts dt { color: var(--soft); } .facts dd { margin: 0; min-width: 0; overflow-wrap: anywhere; }
  .cmds { border: 0; padding: 0; margin: 0; min-width: 0; } .cmds:disabled { opacity: 0.6; }
  .scroll { overflow-x: auto; max-height: 60vh; overflow-y: auto; margin-top: 0.5em; }
  table { width: 100%; border-collapse: collapse; white-space: nowrap; } td.wide { white-space: normal; min-width: 14em; }
  .lab, .narrow { display: none; }
  table :global(th) { text-align: left; position: sticky; top: 0; background: var(--panel); color: var(--soft); }
  table :global(th), td { padding: 0.25em 0.8em 0.25em 0; border-bottom: 1px solid var(--line); vertical-align: top; }
  table :global(th[aria-sort="ascending"]), table :global(th[aria-sort="descending"]) { color: var(--accent); }
  .record { margin-top: 0.15em; } .steps { margin: 0.2em 0 0; padding-left: 1.1em; }
  .strong { font-weight: 600; } .yes { color: var(--ok); } .bad { color: var(--bad); }
  .danger { border-color: var(--bad); color: var(--bad); }
  .link { border: 0; background: none; padding: 0; color: var(--accent); text-align: left; cursor: pointer; }
  @media (max-width: 640px) {
    .narrow { display: block; margin-top: 0.5em; } .scroll { overflow: visible; max-height: none; }
    table, tbody, tr, td { display: block; white-space: normal; } thead { display: none; }
    tr { padding: 0.45em 0; border-bottom: 1px solid var(--line); } td, td.wide { border: 0; padding: 0.1em 0.3em; min-width: 0; overflow-wrap: anywhere; } td.none { display: none; }
    .lab { display: inline; color: var(--soft); margin-right: 0.5em; }
    .facts { grid-template-columns: 1fr; } .facts dd { margin-bottom: 0.3em; }
    td.num { display: inline-block; padding-right: 0.5em; }
  }
</style>
