<script lang="ts">
  // Choosing one dataset of an administrative division (a state, province, territory…): a box to type in, and the list
  // grouped by country, then by name, both in alphabetical order. Countries are named in the page's language by the
  // browser (from their two-letter codes), so no list of country names is kept here.
  //   items: { key, name, country (two letters, such as "US"), note? }   value: the chosen key (bindable)
  let { items, value = $bindable(''), label = 'Datasets' }: { items: { key: string; name: string; country: string; note?: string }[]; value?: string; label?: string } = $props()
  let query = $state(''), at = $state(-1), box = $state<HTMLDivElement>()
  const lang = typeof document !== 'undefined' ? document.documentElement.lang || navigator.language || 'en' : 'en'
  let names: Intl.DisplayNames | null = null
  try { names = new Intl.DisplayNames([lang], { type: 'region' }) } catch { names = null }
  const countryName = (c: string) => { try { return (c && names?.of(c.toUpperCase())) || c.toUpperCase() } catch { return c.toUpperCase() } }
  const fold = (s: string) => s.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase()
  const collator = new Intl.Collator(lang, { sensitivity: 'base' })
  // groups in order, each with its rows in order; the typed words must each appear in the name, the code or the country
  const groups = $derived.by(() => {
    const words = fold(query).split(/\s+/).filter(Boolean)
    const map = new Map<string, { country: string; title: string; rows: typeof items }>()
    for (const it of items) {
      const title = countryName(it.country)
      const hay = fold(`${it.name} ${it.key} ${title} ${it.country}`)
      if (!words.every((w) => hay.includes(w))) continue
      const g = map.get(it.country) || map.set(it.country, { country: it.country, title, rows: [] }).get(it.country)!
      g.rows.push(it)
    }
    const out = [...map.values()].sort((a, b) => collator.compare(a.title, b.title))
    for (const g of out) g.rows.sort((a, b) => collator.compare(a.name, b.name))
    return out
  })
  const flat = $derived(groups.flatMap((g) => g.rows))
  const count = $derived(flat.length)
  function choose(key: string) { value = key; at = flat.findIndex((r) => r.key === key) }
  function keys(e: KeyboardEvent) {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      if (!flat.length) return
      at = e.key === 'ArrowDown' ? Math.min(flat.length - 1, at + 1) : Math.max(0, at - 1)
      value = flat[at].key
      box?.querySelector(`[data-key="${CSS.escape(value)}"]`)?.scrollIntoView({ block: 'nearest' })
    } else if (e.key === 'Enter' && flat.length === 1) {
      e.preventDefault(); choose(flat[0].key)
    }
  }
</script>

<div class="areapick">
  <input type="search" bind:value={query} onkeydown={keys} placeholder="Type to search" aria-label={label} aria-controls="areapick-list" autocomplete="off" spellcheck="false" />
  <div class="list" id="areapick-list" role="listbox" aria-label={label} tabindex="-1" bind:this={box}>
    {#each groups as g (g.country)}
      <div class="country" role="presentation">{g.title}</div>
      {#each g.rows as r (r.key)}
        <button type="button" role="option" aria-selected={value === r.key} class:on={value === r.key} data-key={r.key} onclick={() => choose(r.key)}>
          <span class="grow">{r.name}</span>{#if r.note}<span class="note">{r.note}</span>{/if}
        </button>
      {/each}
    {/each}
    {#if !count}<p class="none">Nothing matches.</p>{/if}
  </div>
</div>

<style>
  .areapick { display: flex; flex-direction: column; gap: 0.3em; width: 100%; max-width: 32em; }
  .areapick input { width: 100%; }
  .list { max-height: 16em; overflow-y: auto; border: 1px solid var(--line, #ccc); border-radius: 6px; padding: 0.2em; }
  .country { font-size: 0.8em; font-weight: 600; color: var(--soft, #666); padding: 0.5em 0.5em 0.2em; position: sticky; top: -0.2em; background: var(--panel, var(--bg, #fff)); }
  .list button { display: flex; width: 100%; gap: 0.6em; align-items: baseline; text-align: left; border: 0; background: transparent; padding: 0.35em 0.6em; border-radius: 4px; min-height: 2.2em; }
  .list button:hover { background: color-mix(in srgb, var(--accent, #36c) 10%, transparent); }
  .list button.on { background: color-mix(in srgb, var(--accent, #36c) 22%, transparent); font-weight: 600; }
  .note { font-size: 0.85em; color: var(--soft, #666); }
  .grow { flex: 1; }
  .none { margin: 0.4em 0.6em; color: var(--soft, #666); font-size: 0.9em; }
</style>
