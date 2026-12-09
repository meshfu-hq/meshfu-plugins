// The Handheld radios plugin's page part (interface version 2): its pane, laid out and behaving like CHIRP.
import { mount as svelteMount, unmount as svelteUnmount } from 'svelte'
import Pane from './Pane.svelte'

let inst: any = null
export function mount(el: HTMLElement, meshfu: any) { inst = svelteMount(Pane, { target: el, props: { meshfu } }) }
export function unmount() { if (inst) { svelteUnmount(inst); inst = null } }
