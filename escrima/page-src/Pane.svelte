<script lang="ts">
  // USB LoRa sticks: each stick MeshFu Escrima (the companion container) sees, the radio it runs as, and the radio it
  // is in MeshFu. Choosing a role starts that program on the stick; "Add to MeshFu" makes it a radio here.
  import { onMount, onDestroy } from 'svelte'
  let { meshfu }: { meshfu: any } = $props()
  const api = (p: string, m = 'GET', b?: any) => meshfu.api(p, m, b)
  const say = (t: string) => meshfu.say(t)
  const admin = meshfu.me().role === 'admin'
  const ROLES: [string, string][] = [['none', 'Off (does not transmit)'], ['meshtastic', 'Meshtastic'], ['meshcore', 'MeshCore'], ['reticulum', 'Reticulum']]
  const STATE: Record<string, string> = { running: 'Running', starting: 'Starting…', stopped: 'Stopped', dark: 'Dark', error: 'Problem' }
  let v = $state<any>(null), err = $state(''), busy = $state(''), logFor = $state(''), lines = $state<string[]>([])
  async function load() {
    try { v = await api('/api/escrima'); err = '' } catch (e: any) { err = e?.message || String(e) }
  }
  async function setRole(s: any, role: string) {
    if (role === s.role) return
    if (role !== 'none' && !confirm(`Run stick ${s.serial} as ${ROLES.find((r) => r[0] === role)?.[1]}?\n\nIt starts transmitting as that kind of radio.`)) { load(); return }
    busy = s.serial
    try { v = await api(`/api/escrima/sticks/${encodeURIComponent(s.serial)}`, 'PUT', { role }); say(`Stick ${s.serial}: ${role === 'none' ? 'off' : role}.`) }
    catch (e: any) { say(e?.message || String(e)); load() }
    busy = ''
  }
  async function addRadio(s: any) {
    busy = s.serial
    try { const out = await api(`/api/escrima/sticks/${encodeURIComponent(s.serial)}/radio`, 'POST'); v = out.sticks; say(`Added to MeshFu as ${out.radio?.label || 'a radio'}.`) }
    catch (e: any) { say(e?.message || String(e)) }
    busy = ''
  }
  async function showLog(s: any) {
    if (logFor === s.serial) { logFor = ''; return }
    logFor = s.serial
    lines = (await api(`/api/escrima/sticks/${encodeURIComponent(s.serial)}/log`).catch(() => ({ lines: [] }))).lines || []
  }
  let timer: any
  onMount(() => { load(); timer = setInterval(load, 5000) })
  onDestroy(() => clearInterval(timer))
</script>

<div class="pane">
  <h2>USB LoRa sticks</h2>
  <p class="soft">Sticks such as the MeshStick have no firmware of their own: MeshFu Escrima, a companion container, runs the program for the radio you choose. One program per stick.</p>
  {#if err}
    <p class="bad">{err}</p>
  {:else if !v}
    <p class="soft">Asking MeshFu Escrima…</p>
  {:else}
    {#if v.dark}<p class="warn">MeshFu Escrima is dark: no stick transmits until MeshFu goes live again.</p>{/if}
    {#if !v.sticks.length}<p>No USB LoRa stick is plugged in.</p>{/if}
    <table>
      <thead><tr><th>Stick</th><th>Runs as</th><th>State</th><th>In MeshFu</th><th></th></tr></thead>
      <tbody>
        {#each v.sticks as s (s.serial)}
          <tr class:gone={!s.plugged_in}>
            <td><span translate="no">{s.serial}</span>{#if s.product}<br /><span class="small soft">{s.product}</span>{/if}{#if !s.plugged_in}<br /><span class="small warn">not plugged in</span>{/if}</td>
            <td>{#if admin}<select value={s.role} disabled={busy === s.serial} onchange={(e) => setRole(s, (e.target as HTMLSelectElement).value)}>
                {#each ROLES as [k, label]}<option value={k}>{label}</option>{/each}</select>
              {:else}{ROLES.find((r) => r[0] === s.role)?.[1] || s.role}{/if}
              {#if s.port}<br /><span class="small soft" translate="no">{s.conn || 'port ' + s.port}</span>{/if}</td>
            <td>{STATE[s.state] || s.state}{#if s.restarts}<br /><span class="small soft">restarted {s.restarts}×</span>{/if}{#if s.note}<br /><span class="small bad">{s.note}</span>{/if}</td>
            <td>{#if s.radio}{s.radio.label}{:else if s.role !== 'none' && admin}<button disabled={busy === s.serial || s.state !== 'running'} onclick={() => addRadio(s)}>Add to MeshFu</button>{:else}<span class="soft">—</span>{/if}</td>
            <td>{#if admin && s.role !== 'none'}<button class="small" onclick={() => showLog(s)}>{logFor === s.serial ? 'Hide log' : 'Log'}</button>{/if}</td>
          </tr>
          {#if logFor === s.serial}<tr><td colspan="5"><pre translate="no">{lines.join('\n') || 'Nothing yet.'}</pre></td></tr>{/if}
        {/each}
      </tbody>
    </table>
    <p class="small soft">A new Meshtastic node has no region and does not transmit until one is set: choose it in the radio's settings after adding it. Escrima {v.version}.</p>
  {/if}
</div>

<style>
  .pane { padding: 0.8em; max-width: 60em; }
  table { width: 100%; border-collapse: collapse; } th, td { text-align: left; padding: 0.4em; border-bottom: 1px solid var(--line, #ccc); vertical-align: top; }
  tr.gone { opacity: 0.6; }
  pre { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 20em; overflow: auto; font-size: 0.8em; }
  .bad { color: var(--bad, #c62828); } .warn { color: var(--warn, #b26a00); } .small { font-size: 0.85em; } .soft { opacity: 0.75; }
</style>
