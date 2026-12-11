<script lang="ts">
  // Where a form goes over the mesh: a radio, then a channel on it or one node. privateOnly: channels without their
  // own key are not offered (triage tags).
  let { radios, privateOnly = false, busy = false, go, cancel }: { radios: any[]; privateOnly?: boolean; busy?: boolean;
    go: (to: { radio: string; channel: number; peer: string | null }) => void; cancel: () => void } = $props()
  let radio = $state(''), how = $state<'channel' | 'node'>('channel'), channel = $state(0), peer = $state('')
  const r = $derived(radios.find((x) => x.id === radio))
  const chans = $derived((r?.channels || []).filter((c: any) => !privateOnly || c.private))
  $effect(() => { if (!radio && radios.length) radio = radios[0].id })
  $effect(() => { if (r && !chans.some((c: any) => c.index === channel)) channel = chans[0]?.index ?? 0 })
  const ready = $derived(!!radio && (how === 'node' ? /^\S{2,40}$/.test(peer.trim()) : chans.some((c: any) => c.index === channel)))
</script>

<div class="sendto">
  {#if !radios.length}<p class="soft small">No radio to send with.</p>
  {:else}
    <label class="row wrap">Radio <select bind:value={radio} style="width:auto">{#each radios as x (x.id)}<option value={x.id}>{x.label}</option>{/each}</select></label>
    <div class="row wrap">
      <label class="row"><input type="radio" value="channel" bind:group={how} style="width:auto" /> To a channel</label>
      <label class="row"><input type="radio" value="node" bind:group={how} style="width:auto" /> To one node</label>
    </div>
    {#if how === 'channel'}
      {#if chans.length}<select bind:value={channel} style="width:auto" aria-label="Channel">{#each chans as c (c.index)}<option value={c.index}>{c.index}: {c.name || '—'}{c.private ? '' : ' (open channel)'}</option>{/each}</select>
      {:else}<p class="soft small">{privateOnly ? 'This radio has no private channel. Send to one node instead.' : 'No channels known for this radio. Open the radio once while it is connected.'}</p>{/if}
    {:else}<input bind:value={peer} placeholder="Node ID, such as !a1b2c3d4" aria-label="Node ID" style="max-width:16em" />{/if}
  {/if}
  <div class="row wrap"><button class="primary" disabled={!ready || busy} onclick={() => go({ radio, channel: how === 'channel' ? channel : 0, peer: how === 'node' ? peer.trim() : null })}>Send</button><button onclick={cancel}>Cancel</button></div>
</div>

<style>
  .sendto { display: flex; flex-direction: column; gap: 0.4em; padding: 0.5em 0; } .wrap { flex-wrap: wrap; }
</style>
