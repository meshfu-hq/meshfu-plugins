// What the Safety pages share: calls to its own routes, times, this device's position, and the words for states.
export function tools(meshfu: any) {
  const say = (t: string) => meshfu.say(t)
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  const stamp = (t: number) => meshfu.format.date(t) + ' ' + meshfu.format.time(t)
  const time = (t: number) => meshfu.format.time(t)
  const ago = (t: number) => meshfu.format.ago(t)
  return { say, api, attempt, stamp, time, ago }
}

export function zone(): string {
  try { return Intl.DateTimeFormat().resolvedOptions().timeZone || '' } catch { return '' }
}

// This device's position, if the browser gives one within a few seconds (it asks the person the first time)
export function here(ms = 8000): Promise<{ lat: number; lon: number } | null> {
  return new Promise((done) => {
    if (typeof navigator === 'undefined' || !navigator.geolocation) return done(null)
    let over = false
    const finish = (p: { lat: number; lon: number } | null) => { if (!over) { over = true; clearTimeout(t); done(p) } }
    const t = setTimeout(() => finish(null), ms)
    navigator.geolocation.getCurrentPosition((p) => finish({ lat: p.coords.latitude, lon: p.coords.longitude }), () => finish(null),
      { enableHighAccuracy: true, timeout: ms, maximumAge: 60000 })
  })
}

// "Send this device's position" is remembered in this browser; off until switched on
export const sendsPosition = () => { try { return localStorage.getItem('meshfu-safety-position') === '1' } catch { return false } }
export const setSendsPosition = (on: boolean) => { try { localStorage.setItem('meshfu-safety-position', on ? '1' : '0') } catch {} }

export const STATE: Record<string, string> = { ok: 'Safe', help: 'Needs help', pickup: 'Pick me up', none: 'No answer yet' }
export const HOW: Record<string, string> = { page: 'on the page', app: 'in an app', message: 'by message', marked: 'marked manually', code: 'on the page', 'by hand': 'manually' }

// a datetime-local input's value for a time (seconds since 1970), in this browser's time zone
export function localInput(t: number): string {
  const d = new Date(t * 1000), p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`
}

// the sentence shown for a notice, written here so that it can be shown in the reader's language
export function noticeWords(n: any): string {
  const who = n.name || '?'
  switch (n.kind) {
    case 'help': return `${who} needs help.`
    case 'pickup': return `${who} asks to be picked up.`
    case 'missed': return `${who} has not checked in.`
    case 'late': return `${who} has checked in after all.`
    case 'duress': return `${who} may be in danger: their duress code was used.`
    case 'fence': return n.entered ? `${who} has entered ${n.area || '?'}.` : `${who} has left ${n.area || '?'}.`
    case 'battery': return `${who}'s radio is running low.`
    case 'ok': return `${who} is safe.`
    default: return n.text || ''
  }
}
