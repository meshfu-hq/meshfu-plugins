// The Coverage estimate plugin's page part (interface version 2): two heat modes on the main map (signal, and hops),
// Coverage and Hops from here buttons in nodes' popups, and its pane.
import { mount as svelteMount, unmount as svelteUnmount } from 'svelte'
import Pane from './Pane.svelte'
import Link from './Link.svelte'

let inst: any = null
let only = '', origin = ''                       // one node's own cloud; hops counted from a node ('' = the home base)
const ABOUT = 'An estimate from terrain and typical hardware figures, for up to 30 nodes: your own and team nodes first, then those nearest the middle of the view. Trees, buildings and antenna placement are not known. Options are under Plugin manager, Coverage estimate.'

function note(est: any, mode: string) {
  if (!est.nodes) return 'No nodes with a position in or near this view.'
  // whole sentences, one per fact, so each can be translated (" · " keeps them apart)
  // named from what the server really counted from (with no home base set, that is a node), and the origin itself
  // (hop 0) is not one of the nodes it reaches
  const used = est.origin || '', from = used && used !== 'home' ? used.split('|').slice(1).join('|') : ''
  const reach = Object.values(est.hops || {}).filter((k: any) => k > 0).length
  return [
    est.nodes === 1 ? '1 node included.' : `${est.nodes} nodes included.`,
    est.unknown_hw ? (est.unknown_hw === 1 ? '1 of them has unknown hardware: 22 dBm and 2 dBi assumed.' : `${est.unknown_hw} of them have unknown hardware: 22 dBm and 2 dBi assumed.`) : '',
    est.no_terrain ? (est.no_terrain === 1 ? '1 of them has no elevation data: flat land assumed.' : `${est.no_terrain} of them have no elevation data: flat land assumed.`) : '',
    mode === 'hops' && used ? (from ? `Counted from ${from}.` : 'Counted from the home base.') : '',
    mode === 'hops' ? (reach === 1 ? '1 node reachable.' : `${reach} nodes reachable.`) : '',
  ].filter(Boolean).join(' · ')
}

export function register(meshfu: any) {
  const area = async (mode: string, v: any) => {
    const q = new URLSearchParams({ w: v.w.toFixed(4), s: v.s.toFixed(4), e: v.e.toFixed(4), n: v.n.toFixed(4), mode })
    if (mode === 'signal' && only) q.set('only', only)
    if (mode === 'hops' && origin) q.set('origin', origin)
    const est = await meshfu.api('/api/coverage/area?' + q)
    if (est.busy) return { busy: true }
    return { image: est.image, corners: est.corners, legend: est.legend || [], note: (only && mode === 'signal' ? 'One node only. ' : '') + note(est, mode),
             buttons: mode === 'signal' && only ? [{ id: 'all', label: 'Show all nodes' }] : mode === 'hops' && origin ? [{ id: 'home', label: 'Count from the home base' }] : [] }
  }
  meshfu.map.heat('reach', 'Estimated coverage (signal)', (v: any) => area('signal', v), { follow: true, about: ABOUT, press: (id: string) => { if (id === 'all') { only = ''; meshfu.map.refreshHeat('reach') } } })
  meshfu.map.heat('hops', 'Estimated coverage by hops', (v: any) => area('hops', v), { follow: true, about: ABOUT, press: (id: string) => { if (id === 'home') { origin = ''; meshfu.map.refreshHeat('hops') } } })
  const where = { positioned: true, rolesNot: ['aircraft', 'ship'] }
  meshfu.map.popup('coverage', { label: 'Coverage', title: "Estimate where this node's signal reaches", ...where }, (n: any) => {
    const k = n.radio + '|' + n.id
    only = only === k ? '' : k
    meshfu.map.showHeat('reach'); meshfu.map.refreshHeat('reach'); meshfu.map.openLayers()
  })
  linkMenus(meshfu)
  meshfu.map.popup('hops', { label: 'Hops from here', title: 'Estimate how many hops each place is from this node', ...where }, (n: any) => {
    only = ''; origin = n.radio + '|' + n.id
    meshfu.map.showHeat('hops'); meshfu.map.refreshHeat('hops'); meshfu.map.openLayers()
  })
}
// ---- the link planner: two ends picked on the map (right-click menu, or a node's popup), worked out on the server
let plan: any = null, linkBox: any = null
function linkMenus(meshfu: any) {
  const picking = plan && !plan.b
  meshfu.map.menu('link', picking ? 'Plan the radio link to here' : 'Plan a radio link from here', (at: any) => pick(meshfu, { lat: at.lat, lon: at.lon, name: at.name || '' }))
  meshfu.map.popup('link', { label: picking ? 'Link to this node' : 'Link from this node', title: 'Whether a radio link between two places should work, from the terrain', positioned: true, rolesNot: ['aircraft', 'ship'] },
    (n: any) => pick(meshfu, { lat: n.lat, lon: n.lon, name: n.name || n.id, key: n.radio + '|' + n.id }))
}
function drawLink(meshfu: any) {
  if (!plan) { meshfu.map.remove('link'); return }
  const pts = [plan.a, plan.b].filter(Boolean)
  const f: any[] = pts.map((p: any) => ({ type: 'Feature', properties: { k: 'end' }, geometry: { type: 'Point', coordinates: [p.lon, p.lat] } }))
  if (plan.b) f.push({ type: 'Feature', properties: { k: 'path', v: plan.result?.verdict || '' }, geometry: { type: 'LineString', coordinates: pts.map((p: any) => [p.lon, p.lat]) } })
  if (plan.result?.worst) f.push({ type: 'Feature', properties: { k: 'worst' }, geometry: { type: 'Point', coordinates: [plan.result.worst.lon, plan.result.worst.lat] } })
  meshfu.map.layer('link', { data: { type: 'FeatureCollection', features: f }, style: [
    { type: 'line', filter: ['==', ['get', 'k'], 'path'], paint: { 'line-width': 3, 'line-color': ['match', ['get', 'v'], 'good', '#2e7d32', 'maybe', '#b26a00', 'unlikely', '#c62828', '#1565c0'] } },
    { type: 'circle', filter: ['==', ['get', 'k'], 'end'], paint: { 'circle-radius': 6, 'circle-color': '#1565c0', 'circle-stroke-color': '#fff', 'circle-stroke-width': 2 } },
    { type: 'circle', filter: ['==', ['get', 'k'], 'worst'], paint: { 'circle-radius': 5, 'circle-color': '#c62828', 'circle-stroke-color': '#fff', 'circle-stroke-width': 2 } }] })
}
function showLink(meshfu: any) {
  meshfu.map.panel('link', (el: HTMLElement) => {
    linkBox = svelteMount(Link, { target: el, props: { meshfu, plan, onclose: () => closeLink(meshfu), onheights: (ah: number, bh: number) => { plan.a.h = ah; plan.b.h = bh; work(meshfu) } } })
    return () => { if (linkBox) { svelteUnmount(linkBox); linkBox = null } }
  })
}
function closeLink(meshfu: any) { plan = null; meshfu.map.unpanel('link'); drawLink(meshfu); linkMenus(meshfu) }
async function work(meshfu: any) {
  plan = { ...plan, busy: true, error: '' }; showLink(meshfu)
  const q = new URLSearchParams({ alat: String(plan.a.lat), alon: String(plan.a.lon), blat: String(plan.b.lat), blon: String(plan.b.lon), ah: String(plan.a.h || 0), bh: String(plan.b.h || 0), a: plan.a.key || '', b: plan.b.key || '' })
  for (let i = 0; i < 20; i++) {
    try {
      const r = await meshfu.api('/api/coverage/link?' + q)
      if (r.busy) { await new Promise((ok) => setTimeout(ok, 1500)); continue }
      plan = { ...plan, busy: false, result: r }
      plan.a.h = r.a.height_m; plan.b.h = r.b.height_m
      break
    } catch (e: any) { plan = { ...plan, busy: false, error: e?.message || String(e) }; break }
  }
  if (plan.busy) plan = { ...plan, busy: false, error: 'The server is busy with another estimate. Try again in a moment.' }
  showLink(meshfu); drawLink(meshfu)
}
function pick(meshfu: any, end: any) {
  if (!plan || plan.b) { plan = { a: end, b: null }; showLink(meshfu); drawLink(meshfu); linkMenus(meshfu); return }
  plan = { ...plan, b: end }; linkMenus(meshfu); work(meshfu)
}

export function mount(el: HTMLElement, meshfu: any) { inst = svelteMount(Pane, { target: el, props: { meshfu } }) }
export function unmount() { if (inst) { svelteUnmount(inst); inst = null } }
