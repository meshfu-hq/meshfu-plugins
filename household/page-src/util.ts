// What the Household pages share: calls to its own routes, this device's position, and the words shown for each choice
// (written here so that each can be shown in the reader's language).
export function tools(meshfu: any) {
  const say = (t: string) => meshfu.say(t)
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  const stamp = (t: number) => meshfu.format.date(t) + ' ' + meshfu.format.time(t)
  return { say, api, attempt, stamp }
}

// this MeshFu's address as the phone that opens a card reaches it: the one this page was opened at
export const base = () => location.origin + location.pathname.replace(/\/[^/]*$/, '')

// this device's position, if the browser gives one within a few seconds (it asks the person the first time)
export function here(ms = 8000): Promise<{ lat: number; lon: number } | null> {
  return new Promise((done) => {
    if (typeof navigator === 'undefined' || !navigator.geolocation) return done(null)
    let over = false
    const finish = (p: { lat: number; lon: number } | null) => { if (!over) { over = true; clearTimeout(t); done(p) } }
    const t = setTimeout(() => finish(null), ms)
    navigator.geolocation.getCurrentPosition((p) => finish({ lat: +p.coords.latitude.toFixed(6), lon: +p.coords.longitude.toFixed(6) }), () => finish(null),
      { enableHighAccuracy: true, timeout: ms, maximumAge: 60000 })
  })
}

// a datetime-local box's value for a time (seconds since 1970), in this browser's time zone, and back
export function localInput(t: number | null | undefined): string {
  if (!t) return ''
  const d = new Date(t * 1000), p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`
}
export const fromInput = (s: string) => { const t = new Date(s).getTime() / 1000; return isFinite(t) ? t : null }

export const KIND: Record<string, string> = { adult: 'Adult', child: 'Child', older: 'Older adult', pet: 'Pet' }
export const MEET: [string, string, string][] = [
  ['near', 'Near home', 'Right outside, for a sudden emergency such as a fire'],
  ['neighborhood', 'In the neighborhood', 'If you cannot get home or must leave the street'],
  ['away', 'Out of the area', 'If you must leave the town'],
]
export const OFFER: Record<string, string> = {
  medical: 'Nurse, doctor or first aid', generator: 'Generator', water: 'Drinking water', food: 'Food to share', shelter: 'A warm place to stay',
  tools: 'Tools', chainsaw: 'Chainsaw', vehicle: 'Four-wheel drive or truck', childcare: 'Childcare', radio: 'Radio operator', petcare: 'Pet care',
}
export const NEED: Record<string, string> = {
  oxygen: 'Oxygen', power: 'Power for a medical device', medicine_cold: 'A cold place for medicine', mobility: 'Help getting around',
  moving: 'Help moving things', transport: 'A ride', childcare: 'Childcare', petcare: 'Pet care', check_on: 'Someone to check in on them',
}
export const STATUS: Record<string, string> = { unknown: 'Not heard from', ok: 'OK', help: 'Needs help' }
export const WHERE: Record<string, string> = { none: 'Do not show where we live', near: 'Show roughly (about 500 m)', exact: 'Show exactly' }
export const LANGS: [string, string][] = [['', 'Leave as each person has it'], ['en-US', 'English (US)'], ['en-GB', 'English (UK)'], ['en-CA', 'English (Canada)'], ['fr', 'Français'], ['es', 'Español']]
export const UNITS: [string, string][] = [['', 'Leave as each person has it'], ['imperial', 'Miles and feet'], ['metric', 'Kilometers and meters']]
