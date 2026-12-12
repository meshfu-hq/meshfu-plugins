<script lang="ts">
  // The Data feed plugin's pane: hand what MeshFu hears to other tools. MQTT for Node-RED, Home Assistant and
  // Grafana; readings to Harbor Scale (Telemetry Harbor). Administrators only.
  // (a plugin now: it reaches MeshFu only through `meshfu`, the page interface, version 2)
  import { onMount } from 'svelte'
  let { meshfu }: { meshfu: any } = $props()
  const say = (t: string) => meshfu.say(t)
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  const admin = meshfu.me().role === 'admin'
  let v = $state<any>(null), m = $state<any>({}), h = $state<any>({}), pw = $state(''), key = $state('')
  async function load() { v = (await attempt(() => api('/api/feed'))) || v; if (v) { m = { ...v.conf.mqtt }; h = { ...v.conf.harbor } } }
  onMount(load)
  async function saveMqtt() { const out = await attempt(() => api('/api/feed', 'PUT', { mqtt: { ...m, password: pw || undefined } })); if (out) { v = out; pw = ''; say('Saved.'); setTimeout(load, 2500) } }
  async function saveHarbor() { const out = await attempt(() => api('/api/feed', 'PUT', { harbor: { ...h, key: key || undefined } })); if (out) { v = out; key = ''; say('Saved.') } }
  async function push() { const out = await attempt(() => api('/api/feed/push', 'POST', {})); if (out) { v = out.view; say(out.pushed ? `Pushed ${out.pushed} readings.` : 'No new readings to push.') } }
</script>

<div class="page">
  <h2>Data feed</h2>
  {#if !admin}<p class="soft">Only administrators set up data feeds.</p>
  {:else if !v}<p class="soft">Loading…</p>
  {:else}
    {#if v.missing?.length}<div class="card warn small"><strong>{`Permissions needed (Plugins › Data feed): ${v.missing.join('; ')}.`}</strong> <span>Those parts won't work until you allow them.</span></div>{/if}
    <div class="card">
      <h3>MQTT (Node-RED, Home Assistant, Grafana, scripts)</h3>
      <p class="small">MeshFu publishes what it hears to your broker as JSON. Nothing is published until this is enabled, and nothing while MeshFu is dark.</p>
      <label class="row check"><input type="checkbox" bind:checked={m.on} style="width:auto" /> Publish to an MQTT broker</label>
      <div class="row wrap">
        <label class="row" style="margin:0">Broker <input bind:value={m.host} placeholder="192.168.1.10 or broker.example.org" style="width:15em" translate="no" /></label>
        <label class="row" style="margin:0">Port <input type="number" bind:value={m.port} style="width:6em" /></label>
        <label class="row" style="margin:0"><input type="checkbox" bind:checked={m.tls} style="width:auto" /> TLS</label>
      </div>
      <div class="row wrap" style="margin-top:0.4em">
        <label class="row" style="margin:0">User <input bind:value={m.user} style="width:10em" autocomplete="off" translate="no" /></label>
        <label class="row" style="margin:0">Password <input type="password" bind:value={pw} placeholder={m.has_password ? 'saved (type to change)' : ''} style="width:12em" autocomplete="new-password" /></label>
        <label class="row" style="margin:0">Topic prefix <input bind:value={m.prefix} style="width:10em" translate="no" /></label>
      </div>
      <div class="row wrap small" style="margin-top:0.5em">Publish:
        <label class="row" style="margin:0"><input type="checkbox" bind:checked={m.kinds.message} style="width:auto" /> messages</label>
        <label class="row" style="margin:0"><input type="checkbox" bind:checked={m.kinds.node} style="width:auto" /> node updates ({v.positions ? 'position, ' : ''}battery)</label>
        <label class="row" style="margin:0"><input type="checkbox" bind:checked={m.kinds.packet} style="width:auto" /> every packet</label>
      </div>
      <label class="row check small" style="margin-top:0.4em"><input type="checkbox" bind:checked={m.private} style="width:auto" /> Also publish direct messages and messages on private channels</label>
      <p class="small soft" style="margin:0.1em 0 0 1.6em">When this is off, only messages on public channels are published. Earlier versions published direct and private-channel messages too. Enable it only if everyone who can read the broker may read them.</p>
      <label class="row check small" style="margin-top:0.4em"><input type="checkbox" bind:checked={m.retain} style="width:auto" /> Keep the last node update on the broker (retained)</label>
      <p class="small soft" style="margin:0.1em 0 0 1.6em">The broker then hands every node's last update, with its position if allowed, to anyone who subscribes later.</p>
      {#if m.on && m.host && !m.tls}<p class="small soft" style="margin:0.4em 0 0">TLS is off: what is published crosses the network unencrypted.</p>{/if}
      <label class="row check small" style="margin-top:0.4em"><input type="checkbox" bind:checked={m.send} style="width:auto" /> Let tools send messages through MeshFu (they publish to <code translate="no">{m.prefix}/send</code>)</label>
      <div class="row" style="margin-top:0.6em"><button class="primary" onclick={saveMqtt}>Save</button><span class="small soft">{v.note.mqtt}{v.note.mqtt_in ? ' · ' + v.note.mqtt_in : ''} · {v.count.published} published, {v.count.received} send requests</span></div>
      <details class="small" style="margin-top:0.6em"><summary>Topics and an example for Node-RED</summary>
        <p translate="no"><code>{m.prefix}/RADIO/message</code> · <code>{m.prefix}/RADIO/node/NODE</code> · <code>{m.prefix}/RADIO/packet</code> · <code>{m.prefix}/status</code></p>
        <p>In Node-RED, add an "mqtt in" node on <code translate="no">{m.prefix}/+/message</code> with output "a parsed JSON object"; <code translate="no">msg.payload.text</code> is the message and <code translate="no">msg.payload.from_name</code> the sender. To send, feed an "mqtt out" node on <code translate="no">{m.prefix}/send</code> with <code translate="no">{'{"radio": "RADIO", "text": "hello", "channel": 0}'}</code>, or <code translate="no">"to": "NODE"</code> in place of the channel for a direct message. Sends count as automatic messages and pass through each radio's airtime limit.</p>
      </details>
    </div>
    <div class="card">
      <h3>Harbor Scale (Telemetry Harbor)</h3>
      <p class="small">Pushes every node's new readings to your harbor: the node is the "ship", the kind of reading the "cargo". Use a General harbor; copy its address and key from the service's dashboard.</p>
      <label class="row check"><input type="checkbox" bind:checked={h.on} style="width:auto" /> Push readings</label>
      <div class="row wrap">
        <label class="row grow" style="margin:0">Harbor address <input bind:value={h.url} placeholder="https://harborscale.com/api/v2/ingest/YOUR_HARBOR_ID" translate="no" /></label>
      </div>
      <div class="row wrap" style="margin-top:0.4em">
        <label class="row" style="margin:0">Key <input type="password" bind:value={key} placeholder={h.has_key ? 'saved (type to change)' : ''} style="width:16em" autocomplete="new-password" /></label>
        <label class="row" style="margin:0">Every <select bind:value={h.minutes} style="width:auto">{#each [1, 5, 15, 30, 60] as n}<option value={n}>{n} min</option>{/each}</select></label>
      </div>
      <div class="row" style="margin-top:0.6em"><button class="primary" onclick={saveHarbor}>Save</button><button onclick={push}>Push now</button><span class="small soft">{v.note.harbor} · {v.count.pushed} pushed since start</span></div>
    </div>
    <div class="card small"><h3>Grafana</h3><p>Grafana can read MeshFu three ways: the Prometheus feed of the Telemetry plugin, a database that Node-RED fills from the MQTT feed above, or Harbor Scale's own Grafana.</p></div>
  {/if}
</div>

<style>
  .warn { border-color: #d9a400; background: color-mix(in srgb, #d9a400 12%, transparent); }
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; max-width: 58em; min-width: 0; } .wrap { flex-wrap: wrap; }
</style>
