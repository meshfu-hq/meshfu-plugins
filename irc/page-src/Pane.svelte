<script lang="ts">
  // The IRC gateway plugin's pane: the mesh in Pidgin and other chat apps. Administrators switch it on; everyone
  // signs in from their app with their MeshFu name and password.
  // (a plugin now: it reaches MeshFu only through `meshfu`, the page interface, version 2)
  import { onMount } from 'svelte'
  let { meshfu }: { meshfu: any } = $props()
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  const say = (t: string) => meshfu.say(t)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  const admin = meshfu.me().role === 'admin'
  let v = $state<any>(null), port = $state(6667)
  async function load() { v = (await attempt(() => api('/api/irc'))) || v; if (v) port = v.conf.port }
  onMount(load)
  const save = async (body: object) => { const out = await attempt(() => api('/api/irc', 'PUT', body)); if (out) { v = out; say('Saved.') } }
</script>

<div class="page">
  <h2>Chat apps (IRC)</h2>
  {#if !admin}<p class="soft">An administrator enables this. Ask them for the address and port, then add an IRC account in your chat app with your MeshFu name as the nickname and your MeshFu password as the server password.</p>
  {:else if !v}<p class="soft">Loading…</p>
  {:else}
    <div class="card">
      <label class="row check"><input type="checkbox" checked={v.conf.on} onchange={(e) => save({ on: e.currentTarget.checked, port })} style="width:auto" /> Allow chat apps to connect</label>
      <div class="row"><label class="row" style="margin:0">Port <input type="number" bind:value={port} style="width:7em" /></label><button onclick={() => save({ port })}>Save port</button><span class="small soft">{v.note}</span></div>
      <p class="small soft">The connection is not encrypted, so use it on a network you trust. People signed in now: {v.people.length ? v.people.join(', ') : 'none'}.</p>
    </div>
    <div class="card small">
      <h3>Setting up Pidgin</h3>
      <ol>
        <li>Accounts, Manage Accounts, Add. Protocol: <strong>IRC</strong>.</li>
        <li>Username: your MeshFu name. Server: <code translate="no">{location.hostname}</code>. Password: your MeshFu password.</li>
        <li>On the Advanced tab: Port <code translate="no">{v.conf.port}</code>, and clear "Use SSL".</li>
        <li>Buddies, Join a Chat, pick the account, and use "Room List" or type a room name: {#each v.rooms.slice(0, 6) as r}<code translate="no">{r}</code> {/each}{v.rooms.length > 6 ? '…' : ''}</li>
      </ol>
      <p>Each channel of each radio is a room. What a node says appears under its name; a line you type in a room is sent on that channel; a private message to a node's name is a direct message. HexChat, irssi and phone IRC apps work the same way. Accounts with the viewer role can read but not send.</p>
    </div>
  {/if}
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; max-width: 54em; min-width: 0; } ol { padding-left: 1.4em; } li { margin: 0.3em 0; }
</style>
