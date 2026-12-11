<script lang="ts">
  // What is read over the mesh, and where: nothing until an administrator chooses radios and channels. Every switch
  // starts off.
  let { v, api, attempt, reload }: { v: any; api: any; attempt: any; reload: () => void } = $props()
  let c = $state<any>(null)
  $effect(() => { if (v.conf && !c) c = JSON.parse(JSON.stringify(v.conf)) })
  const listen = (rid: string) => (c.listen[rid] ||= { direct: false, channels: [] })
  function toggleCh(rid: string, idx: number, on: boolean) { const l = listen(rid); l.channels = on ? [...new Set([...l.channels, idx])] : l.channels.filter((x: number) => x !== idx) }
  async function save() { const out = await attempt(() => api('/api/teams/settings', 'PUT', c)); if (out) { c = JSON.parse(JSON.stringify(out)); reload() } }
</script>

{#if c}
<div class="card">
  <h3 style="margin-top:0">What is read over the mesh</h3>
  {#if !v.can.hear}<p class="small soft">Allow this plugin to read messages first (its permissions). Until then nothing below is read.</p>{/if}
  <p class="small">On the radios and channels checked here, MeshFu reads:</p>
  <ul class="small">
    <li>Status and check-ins from the nodes of members of the board.<div translate="no"><code>STATUS AVAILABLE</code> <code>STATUS DEPLOYED where</code> <code>STATUS OUT</code> <code>CHECK IN</code></div></li>
    <li>ICS-213 messages and their replies.<div translate="no"><code>ICS213 #12 …</code></div></li>
    <li>Triage tags.<div translate="no"><code>TRIAGE A123 RED …</code></div></li>
  </ul>
  {#each v.radios || [] as r (r.id)}
    <div class="radio">
      <strong>{r.label}</strong>
      <div class="row wrap">
        <label class="row"><input type="checkbox" checked={!!c.listen[r.id]?.direct} onchange={(e) => (listen(r.id).direct = e.currentTarget.checked)} style="width:auto" /> Direct messages</label>
        {#each r.channels as ch (ch.index)}<label class="row"><input type="checkbox" checked={(c.listen[r.id]?.channels || []).includes(ch.index)} onchange={(e) => toggleCh(r.id, ch.index, e.currentTarget.checked)} style="width:auto" /> <span translate="no">{ch.index}: {ch.name || '—'}</span></label>{/each}
      </div>
    </div>
  {:else}<p class="soft small">No radios.</p>{/each}
  <label class="row"><input type="checkbox" bind:checked={c.answer} style="width:auto" /> Answer status and check-in messages sent directly (one short line, through the plugin's sending limit)</label>
  <label class="row"><input type="checkbox" bind:checked={c.map_triage} style="width:auto" /> Show triage tags on the map (tag and color only, to everyone who can see the map)</label>
  <div class="grid">
    <label>Overdue after (minutes without a check-in)<input type="number" min="5" max="1440" bind:value={c.overdue_min} /></label>
    <label>Longest message the radios take (bytes)<input type="number" min="60" max="230" bind:value={c.part_bytes} /></label>
  </div>
  <p class="small soft">Longer ICS-213 messages go in numbered parts. Leave room for a call sign if a radio identifies each message.</p>
  <div class="row"><span class="grow"></span><button class="primary" onclick={save}>Save</button></div>
</div>
{/if}

<style>
  .wrap { flex-wrap: wrap; } .radio { padding: 0.4em 0; border-top: 1px solid var(--line); }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(15em, 1fr)); gap: 0.5em; margin-top: 0.5em; } .grid label { display: flex; flex-direction: column; gap: 0.2em; }
  code { overflow-wrap: anywhere; display: inline-block; background: color-mix(in srgb, var(--ink) 10%, transparent); padding: 0 0.3em; border-radius: 3px; margin: 0.1em 0.3em 0.1em 0; }
</style>
