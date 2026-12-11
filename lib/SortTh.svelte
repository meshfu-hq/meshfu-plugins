<script lang="ts">
  // A table heading that sorts its table by this column; again, the other way (lib/sorting.svelte.ts). A copy of
  // MeshFu's web/src/ui/SortTh.svelte, with its look inside, since a plugin page brings its own styles.
  import type { Sorter } from './sorting.svelte'
  let { s, key, label = '', title = '' }: { s: Sorter<any>; key: string; label?: string; title?: string } = $props()
</script>

<th aria-sort={s.aria(key) || 'none'}><button type="button" class="sorth" onclick={() => s.by(key)} title={title || undefined}>{label || s.cols[key]?.label || key}</button></th>

<style>
  .sorth { border: 0; background: none; padding: 0; margin: 0; font: inherit; font-weight: 600; color: inherit; cursor: pointer; text-align: inherit; white-space: nowrap; }
  .sorth:hover { color: var(--accent); }
  th[aria-sort="ascending"] .sorth::after { content: ' ▲'; font-size: 0.75em; }
  th[aria-sort="descending"] .sorth::after { content: ' ▼'; font-size: 0.75em; }
</style>
