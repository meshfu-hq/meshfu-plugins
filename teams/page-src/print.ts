// Printing the forms: each one laid out like FEMA's form (ICS-205, ICS-213, ICS-214, with FEMA's box numbers and
// headings, in English as FEMA prints them), in a frame of its own so nothing else on the page comes out with it.
const esc = (s: any) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]!)
const pad = (n: number) => String(n).padStart(2, '0')
export const dateOf = (t?: number | null) => { if (!t) return ''; const d = new Date(t * 1000); return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}` }
export const timeOf = (t?: number | null) => { if (!t) return ''; const d = new Date(t * 1000); return `${pad(d.getHours())}${pad(d.getMinutes())}` }
// an operational period as typed in a date and time box ("2026-12-11T06:00") -> [date, time]
const split = (s?: string) => { const m = /^(\d{4}-\d{2}-\d{2})(?:T(\d{2}):(\d{2}))?/.exec(s || ''); return m ? [m[1], m[2] ? m[2] + m[3] : ''] : [s || '', ''] }

const CSS = `@page{size:letter;margin:12mm}body{margin:0;font:9.5pt/1.3 Arial,Helvetica,sans-serif;color:#000;background:#fff}
h1{font-size:13pt;margin:0 0 2mm;text-align:center}table{width:100%;border-collapse:collapse}td,th{border:1px solid #000;padding:1.2mm 1.6mm;vertical-align:top;text-align:left}
th{font-weight:bold;background:#eee;font-size:8.5pt}.lab{font-weight:bold;font-size:8.5pt;display:block}.v{min-height:5mm;white-space:pre-wrap;overflow-wrap:anywhere}
.big{min-height:60mm}.mid{min-height:28mm}.foot td{font-size:8.5pt}.rows td{font-size:8.5pt;height:6mm}.sig{min-height:8mm}.page{break-after:page}.page:last-child{break-after:auto}`

function show(title: string, body: string) {
  const f = document.createElement('iframe')
  f.style.cssText = 'position:fixed;right:0;bottom:0;width:0;height:0;border:0'
  document.body.appendChild(f)
  const d = f.contentDocument!
  d.open(); d.write(`<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>${esc(title)}</title><style>${CSS}</style></head><body>${body}</body></html>`); d.close()
  setTimeout(() => { f.contentWindow!.focus(); f.contentWindow!.print(); setTimeout(() => f.remove(), 60000) }, 300)
}
const box = (n: string, label: string, value: any, cls = '') => `<span class="lab">${n ? n + '. ' : ''}${esc(label)}</span><div class="v ${cls}">${esc(value)}</div>`

function period(n: string, i: any) {
  const [df, tf] = split(i?.period_from), [dt, tt] = split(i?.period_to)
  return `<span class="lab">${n}. Operational Period:</span><div class="v">Date From: ${esc(df)} &nbsp; Date To: ${esc(dt)}<br>Time From: ${esc(tf)} &nbsp; Time To: ${esc(tt)}</div>`
}

export function print205(i: any) {
  const p = i.plan || {}, rows = (p.rows || []) as any[], now = Date.now() / 1000
  const per = 14, pages: any[][] = []
  for (let n = 0; n < Math.max(1, rows.length); n += per) pages.push(rows.slice(n, n + per))
  const body = pages.map((chunk, k) => `<div class="page"><h1>INCIDENT RADIO COMMUNICATIONS PLAN (ICS 205)</h1>
<table><tr><td style="width:34%">${box('1', 'Incident Name:', i.name)}</td><td style="width:26%">${box('2', 'Date/Time Prepared:', `Date: ${dateOf(now)}  Time: ${timeOf(now)}`)}</td><td>${period('3', i)}</td></tr></table>
<table class="rows"><tr><th colspan="11">4. Basic Radio Channel Use:</th></tr>
<tr><th>Zone Grp.</th><th>Ch #</th><th>Function</th><th>Channel Name/Trunked Radio System Talkgroup</th><th>Assignment</th><th>RX Freq N or W</th><th>RX Tone/NAC</th><th>TX Freq N or W</th><th>TX Tone/NAC</th><th>Mode (A, D, or M)</th><th>Remarks</th></tr>
${[...chunk, ...Array(Math.max(0, per - chunk.length)).fill({})].map((r: any) => `<tr><td>${esc(r.zone)}</td><td>${esc(r.ch)}</td><td>${esc(r.function)}</td><td>${esc(r.name)}</td><td>${esc(r.assignment)}</td><td>${esc(r.rx)}</td><td>${esc(r.rx_tone)}</td><td>${esc(r.tx)}</td><td>${esc(r.tx_tone)}</td><td>${esc(r.mode)}</td><td>${esc(r.remarks)}</td></tr>`).join('')}</table>
<table><tr><td>${box('5', 'Special Instructions:', k === 0 ? p.special : '', 'mid')}</td></tr>
<tr><td>${box('6', 'Prepared by (Communications Unit Leader):', `Name: ${p.prepared_by || ''}${p.prepared_position ? ' (' + p.prepared_position + ')' : ''}        Signature: ____________________`)}</td></tr></table>
<table class="foot"><tr><td>ICS 205</td><td>IAP Page ______</td><td>Date/Time: ${dateOf(now)} ${timeOf(now)}</td><td>Page ${k + 1} of ${pages.length}</td></tr></table></div>`).join('')
  show('ICS 205 ' + (i.name || ''), body)
}

export function print213(f: any, incidentName: string) {
  const a = f.approved || {}
  const body = `<div class="page"><h1>GENERAL MESSAGE (ICS 213)</h1>
<table><tr><td colspan="2">${box('1', 'Incident Name (Optional):', incidentName)}</td></tr>
<tr><td style="width:50%">${box('2', 'To (Name and Position):', f.to_)}</td><td>${box('3', 'From (Name and Position):', f.from_ || f.node_name || '')}</td></tr>
<tr><td>${box('4', 'Subject:', f.subject)}</td><td><table style="border:0"><tr><td style="border:0;padding:0;width:50%">${box('5', 'Date:', dateOf(f.sent || f.t))}</td><td style="border:0;padding:0">${box('6', 'Time:', timeOf(f.sent || f.t))}</td></tr></table></td></tr>
<tr><td colspan="2">${box('7', 'Message:', f.message, 'big')}</td></tr>
<tr><td colspan="2">${box('8', 'Approved by:', `Name: ${a.name || ''}      Signature: ____________________      Position/Title: ${a.position || ''}`)}</td></tr>
<tr><th colspan="2">REPLY</th></tr>
<tr><td colspan="2">${box('9', 'Reply:', f.reply || '', 'mid')}</td></tr>
<tr><td colspan="2">${box('10', 'Replied by:', `Name: ${f.reply_by || ''}      Position/Title: ______________      Signature: ______________      Date/Time: ${f.reply_t ? dateOf(f.reply_t) + ' ' + timeOf(f.reply_t) : ''}`)}</td></tr></table>
<table class="foot"><tr><td>ICS 213${f.number ? ' · #' + esc(f.number) : ''}${f.dir === 'in' ? ' · received over the mesh' : f.sent ? ' · sent over the mesh' : ''}</td></tr></table></div>`
  show('ICS 213 #' + (f.number || ''), body)
}

export function print214(i: any, log: any[]) {
  const h = i.header || {}, res = (h.resources || []) as any[], per = 24, pages: any[][] = []
  for (let n = 0; n < Math.max(1, log.length); n += per) pages.push(log.slice(n, n + per))
  const now = Date.now() / 1000
  const body = pages.map((chunk, k) => `<div class="page"><h1>ACTIVITY LOG (ICS 214)</h1>
<table><tr><td style="width:40%">${box('1', 'Incident Name:', i.name)}</td><td>${period('2', i)}</td></tr>
<tr><td>${box('3', 'Name:', h.name)}</td><td><table style="border:0"><tr><td style="border:0;padding:0;width:50%">${box('4', 'ICS Position:', h.position)}</td><td style="border:0;padding:0">${box('5', 'Home Agency (and Unit):', h.agency)}</td></tr></table></td></tr></table>
${k === 0 ? `<table class="rows"><tr><th colspan="3">6. Resources Assigned:</th></tr><tr><th>Name</th><th>ICS Position</th><th>Home Agency (and Unit)</th></tr>
${[...res, ...Array(Math.max(0, 4 - res.length)).fill({})].map((r: any) => `<tr><td>${esc(r.name)}</td><td>${esc(r.position)}</td><td>${esc(r.agency)}</td></tr>`).join('')}</table>` : ''}
<table class="rows"><tr><th colspan="2">7. Activity Log:</th></tr><tr><th style="width:22%">Date/Time</th><th>Notable Activities</th></tr>
${chunk.map((e: any) => `<tr><td>${dateOf(e.t)} ${timeOf(e.t)}</td><td>${esc(e.text)}${e.who ? ' (' + esc(e.who) + ')' : ''}</td></tr>`).join('')}</table>
<table><tr><td>${box('8', 'Prepared by:', `Name: ${h.prepared_by || ''}      Position/Title: ${h.prepared_position || ''}      Signature: ____________________`)}</td></tr></table>
<table class="foot"><tr><td>ICS 214, Page ${k + 1}</td><td>Date/Time: ${dateOf(now)} ${timeOf(now)}</td></tr></table></div>`).join('')
  show('ICS 214 ' + (i.name || ''), body)
}

export function printPatients(i: any, patients: any[]) {
  const now = Date.now() / 1000
  const body = `<div class="page"><h1>PATIENT TRACKING (START TRIAGE)</h1>
<table><tr><td style="width:50%">${box('', 'Incident Name:', i.name)}</td><td>${box('', 'Date/Time:', dateOf(now) + ' ' + timeOf(now))}</td></tr></table>
<table class="rows"><tr><th>Tag</th><th>Color</th><th>Where found</th><th>Taken to</th><th>Note</th><th>Listed</th><th>Changed</th></tr>
${patients.map((p: any) => `<tr><td>${esc(p.tag)}</td><td>${esc(String(p.color).toUpperCase())}</td><td>${esc(p.where_)}${p.lat != null ? ' (' + p.lat.toFixed(5) + ', ' + p.lon.toFixed(5) + ')' : ''}</td><td>${esc(p.dest)}</td><td>${esc(p.note)}</td><td>${timeOf(p.t)}</td><td>${timeOf(p.changed)}</td></tr>`).join('')}</table>
<table class="foot"><tr><td>Private: patient information. Keep it only as long as the rules you work under require.</td></tr></table></div>`
  show('Patients ' + (i.name || ''), body)
}
