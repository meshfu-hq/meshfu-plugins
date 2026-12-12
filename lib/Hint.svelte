<script lang="ts">
  // A small "?" beside a setting: one press shows what it does, in plain words; another press hides it again. A copy
  // of MeshFu's web/src/ui/Hint.svelte, with its look inside; MeshFu translates the words as it does the rest of the
  // page. It may sit inside a <label>: pressing it, or the words it shows, never changes the setting.
  //   <label class="tick"><input type="checkbox" bind:checked={x} /> Monthly drill<Hint text="Once a month, a practice message..." /></label>
  let { text }: { text: string } = $props()
  let open = $state(false)
  const id = 'hint-' + Math.random().toString(36).slice(2, 9)
  const stop = (e: Event) => { e.preventDefault(); e.stopPropagation() }
</script>

<button type="button" class="hint" aria-expanded={open} aria-controls={id} aria-label="What is this?" title="What is this?"
  onclick={(e) => { stop(e); open = !open }}>?</button>{#if open}<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_noninteractive_element_interactions --><span class="hint-text" id={id} role="note" onclick={stop}>{text}</span>{/if}

<style>
  .hint {
    display: inline-flex; align-items: center; justify-content: center; width: 1.35em; height: 1.35em; min-width: 0; padding: 0;
    margin-left: 0.35em; border-radius: 50%; font-size: 0.8em; font-weight: 700; line-height: 1; vertical-align: middle;
    background: transparent; border: 1px solid var(--line); color: var(--soft); cursor: pointer; flex: none;
  }
  .hint[aria-expanded='true'] { border-color: var(--accent); color: var(--accent); }
  .hint-text {
    display: block; flex-basis: 100%; width: 100%; margin: 0.25em 0 0.4em; padding: 0.4em 0.6em; border-left: 3px solid var(--accent);
    background: var(--bg); font-size: 0.92em; font-weight: 400; line-height: 1.4; color: var(--ink); cursor: default; white-space: normal;
  }
</style>
