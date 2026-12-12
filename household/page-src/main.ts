// The Household plugin's page part (interface version 2): its pane, and catching a card opened from a phone's camera.
import { mount as svelteMount, unmount as svelteUnmount } from 'svelte'
import Pane from './Pane.svelte'
import { catchCode } from './join'

let inst: any = null
export function mount(el: HTMLElement, meshfu: any) { inst = svelteMount(Pane, { target: el, props: { meshfu } }) }
export function unmount() { if (inst) { svelteUnmount(inst); inst = null } }

export function register(meshfu: any) {
  if (catchCode()) meshfu.open({ pane: true })
  return () => {}
}
