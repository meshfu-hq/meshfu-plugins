<script lang="ts">
  // "Sort" with every column of a list, both ways, for lists without headings (lib/sorting.svelte.ts). A copy of
  // MeshFu's web/src/ui/SortPick.svelte, with its look inside.
  import type { Sorter } from './sorting.svelte'
  let { s, label = 'Sort' }: { s: Sorter<any>; label?: string } = $props()
</script>

<label class="sortpick small">{label} <select value={s.key + ':' + s.dir} onchange={(e) => { const [k, d] = e.currentTarget.value.split(':'); s.set(k, d as 'asc' | 'desc') }}>
  {#each s.options() as [v, text] (v)}<option value={v}>{text}</option>{/each}</select></label>

<style>
  .sortpick { display: inline-flex; gap: 0.4em; align-items: center; margin: 0; color: var(--soft); }
  .sortpick select { width: auto; max-width: 16em; padding: 0.2em 0.4em; }
</style>
