<script lang="ts">
  // The Translation plugin's pane: what is installed, a box to try it, and how to add languages.
  // (a plugin now: it reaches MeshFu only through `meshfu`, the page interface, version 2)
  import { onMount } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const api = (p: string, m = 'GET', b?: any) => meshfu.api(p, m, b)
  async function attempt(fn: () => Promise<any>) { try { return await fn() } catch (e: any) { meshfu.say(e?.message || String(e)); return null } }

  let st = $state<any>(null), text = $state(''), to = $state(''), out = $state<any>(null), busy = $state(false)
  const admin = meshfu.me().role === 'admin'
  // fetching languages from this page: choose them, press, watch it come in
  let want = $state<Record<string, boolean>>({}), timer: any = null
  async function load() {
    st = await attempt(() => api('/api/translate'))
    clearTimeout(timer)
    if (st?.job?.state === 'working') timer = setTimeout(load, 1500)
  }
  onMount(() => { load(); to = (meshfu.prefs().lang || 'en').slice(0, 2); const off = meshfu.on('granted', load); return () => { off?.(); clearTimeout(timer) } })
  // both lists sort by name, either way
  const pairSort = sorter<any>('translate-pairs', { name: { label: 'Name', get: (p) => p.name } }, 'name')
  const offerSort = sorter<[string, string]>('translate-offered', { name: { label: 'Name', get: (o) => o[1] } }, 'name')
  const offered = $derived(offerSort.sort(Object.entries(st?.offered || {}).filter(([c]) => !(st?.languages || []).includes(c)) as [string, string][]))
  const chosen = $derived(Object.keys(want).filter((k) => want[k]))
  const mb = (n: number) => Math.max(1, Math.round(n / 1048576)) + ' MB'
  let asking = $state(false)
  async function getThem() {
    asking = true
    if (await attempt(() => api('/api/translate/fetch', 'POST', { langs: chosen }))) { want = {}; await load() }
    asking = false
  }
  async function go(e: Event) {
    e.preventDefault(); busy = true
    out = await attempt(() => api('/api/translate', 'POST', { text, to }))
    busy = false
  }
</script>

<div class="page">
  <h2>Translation</h2>
  <p class="small soft">Messages are translated on this server. Nothing is sent to the internet. In chats, a translated message always shows the original above the translation, and what you write can be translated before you send it (the 🌐 button beside the message box).</p>
  {#if st}
    <div class="card">
      <div class="row"><h3 class="grow">Installed</h3>{#if st.pairs.length > 1}<SortPick s={pairSort} />{/if}</div>
      {#if !st.engine}<p class="bad">The translation engine is not installed on this server. It comes with MeshFu Super; elsewhere an administrator can install it with: <code>pip install ctranslate2 sentencepiece py3langid</code></p>{/if}
      {#each pairSort.sort(st.pairs) as p}<span class="chip pair">{p.name}</span>{:else}<p class="soft">No language models are installed.</p>{/each}
    </div>
    {#if admin}
      <div class="card">
        <div class="row"><h3 class="grow">Add languages</h3>{#if offered.length > 1 && st.job?.state !== 'working'}<SortPick s={offerSort} />{/if}</div>
        <p class="small soft">Each language is two models, to and from English, of about 60 to 100 MB each, from the Argos Translate project. After that it works with no internet.</p>
        {#if st.job?.state === 'working'}<p class="small">{st.job.total ? `Fetching ${st.job.step}: ${Math.round((100 * st.job.done) / st.job.total)}% of ${mb(st.job.total)}` : `Fetching ${st.job.step}…`}</p>
        {:else}
          {#if st.job?.state === 'failed'}<p class="small bad">It did not finish: {st.job.error}</p>{/if}
          {#if st.job?.state === 'done' && st.job.got?.length}<p class="small ok">{st.job.got.length === 1 ? 'Added 1 model.' : `Added ${st.job.got.length} models.`}</p>{/if}
          <div class="langs">{#each offered as [code, name] (code)}<label><input type="checkbox" bind:checked={want[code]} /> {name}</label>{/each}</div>
          <div class="row"><button class="primary" onclick={getThem} disabled={asking || !chosen.length || !st.can_fetch || st.dark || !st.engine}>{chosen.length > 1 ? `Fetch ${chosen.length} languages` : 'Fetch'}</button>
            {#if !st.can_fetch}<span class="small bad">Translation needs permission to reach the internet first.</span> <button onclick={() => meshfu.open({ permissions: true })}>Allow it…</button>{/if}
            {#if st.dark}<span class="small bad">MeshFu is dark, so nothing is fetched.</span>{/if}</div>
        {/if}
        <p class="small soft">{`With no internet, a model file (.argosmodel) can be added on the server with ${'meshfu translate add FILE'}, or in a translation data pack (Plugin manager, Data packs).`}</p>
      </div>
    {/if}
    <p class="small soft">Options (translating automatically, and into which language) are under this plugin in the Plugin manager.</p>
    <form class="card" onsubmit={go}>
      <h3>Try it</h3>
      <textarea bind:value={text} rows="3" maxlength="1000" placeholder="Type or paste text in any installed language" aria-label="Text to translate"></textarea>
      <div class="row" style="margin-top:0.5em"><label class="row" style="margin:0">Into <select bind:value={to} style="width:auto">{#each st.languages as l}<option value={l}>{st.names[l] || l}</option>{/each}</select></label>
        <button class="primary" disabled={busy || !text.trim()}>{busy ? 'Translating…' : 'Translate'}</button></div>
      {#if out}
        <p class="result">{#if out.text}{out.text}{:else if out.same}{`Already in ${st.names[out.to] || out.to}.`}{:else}The language could not be determined with confidence (short messages are hard to identify), so it was left as it is.{/if}</p>
        {#if out.text}<p class="small soft">Detected: {st.names[out.from] || out.from}</p>{/if}
      {/if}
    </form>
    <p class="small soft">Machine translation makes mistakes, especially with short messages, names, call signs and abbreviations. For anything that matters, confirm in plain words.</p>
  {:else}<p class="soft">Loading…</p>{/if}
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; max-width: 52em; }
  /* the languages run down each column in their order (alphabetical), then on to the next column: a list is read
     downwards, and across rows the order was hard to follow */
  .langs { columns: 11em auto; column-gap: 1.2em; margin: 0.4em 0 0.6em; }
  .langs label { display: flex; gap: 0.35em; align-items: center; margin: 0 0 0.15em; color: var(--ink); break-inside: avoid; } .langs input { width: auto; margin: 0; }
  .pair { background: var(--accent); margin: 0 0.4em 0.4em 0; } .result { font-size: 1.1em; margin: 0.8em 0 0.2em; }
</style>
