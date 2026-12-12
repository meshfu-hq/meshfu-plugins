// Printing: the family plan on one page, wallet cards (credit-card size, cut along the lines), and a person's join card.
// Each is printed from a frame of its own so nothing else on the page comes out with it. Words are passed in already
// in the reader's language (the page translates them before printing).
const esc = (s: any) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]!)

const CSS = `@page{size:letter;margin:12mm}body{margin:0;font:10pt/1.35 Arial,Helvetica,sans-serif;color:#000;background:#fff}
h1{font-size:16pt;margin:0 0 3mm}h2{font-size:11pt;margin:4mm 0 1.5mm;border-bottom:1.5px solid #000}table{width:100%;border-collapse:collapse}
td,th{border:1px solid #777;padding:1.2mm 1.6mm;vertical-align:top;text-align:left}th{background:#eee;font-size:9pt}.soft{color:#444;font-size:8.5pt}
.cards{display:flex;flex-wrap:wrap;gap:0}.wc{width:85.6mm;height:54mm;box-sizing:border-box;border:1px dashed #999;padding:2.5mm 3mm;font-size:7.4pt;line-height:1.25;overflow:hidden;break-inside:avoid}
.wc b{font-size:8.4pt}.wc .t{font-size:9pt;font-weight:bold;border-bottom:1px solid #000;margin-bottom:1mm}.qr{display:flex;gap:3mm;align-items:flex-start}.qr svg{width:30mm;height:30mm}
.join .qr svg{width:38mm;height:38mm}.note{white-space:pre-wrap}`

function show(title: string, body: string) {
  const f = document.createElement('iframe')
  f.style.cssText = 'position:fixed;right:0;bottom:0;width:0;height:0;border:0'
  document.body.appendChild(f)
  const d = f.contentDocument!
  d.open(); d.write(`<!DOCTYPE html><html lang="${esc(document.documentElement.lang || 'en')}"><head><meta charset="utf-8"><title>${esc(title)}</title><style>${CSS}</style></head><body>${body}</body></html>`); d.close()
  setTimeout(() => { f.contentWindow!.focus(); f.contentWindow!.print(); setTimeout(() => f.remove(), 60000) }, 300)
}

const where = (p: any) => [p?.name, p?.where].filter(Boolean).join(', ') + (p?.lat != null ? ` (${(+p.lat).toFixed(5)}, ${(+p.lon).toFixed(5)})` : '')

export type Words = Record<string, string>

export function printPlan(h: any, w: Words, notes: boolean) {
  const meet = [['near', w.near], ['neighborhood', w.neighborhood], ['away', w.away]]
  const body = `<h1>${esc(w.title)}: ${esc(h.name)}</h1>
<p class="soft">${esc(w.made)} ${esc(new Date().toLocaleDateString())}${h.home?.where ? ' · ' + esc(h.home.where) : ''}${h.phone ? ' · ' + esc(h.phone) : ''}</p>
<h2>${esc(w.meetHead)}</h2><table>${meet.map(([k, label]) => `<tr><th style="width:28%">${esc(label)}</th><td>${esc(where(h.meet?.[k]))}</td></tr>`).join('')}</table>
<h2>${esc(w.callHead)}</h2><table><tr><th>${esc(w.name)}</th><th>${esc(w.phone)}</th><th>${esc(w.note)}</th></tr>
${(h.call || []).map((c: any) => `<tr><td>${esc(c.name)}</td><td>${esc(c.phone)}</td><td>${esc(c.note)}</td></tr>`).join('') || `<tr><td colspan="3">&nbsp;</td></tr>`}</table>
<h2>${esc(w.peopleHead)}</h2><table><tr><th>${esc(w.name)}</th><th>${esc(w.kind)}</th><th>${esc(w.phone)}</th><th>${esc(w.takes)}</th>${notes ? `<th>${esc(w.notes)}</th>` : ''}</tr>
${(h.members || []).map((m: any) => `<tr><td>${esc(m.name)}</td><td>${esc(w['k_' + m.kind] || m.kind)}</td><td>${esc(m.phone)}</td><td>${esc(m.takes)}</td>${notes ? `<td class="note">${esc(m.notes)}</td>` : ''}</tr>`).join('')}</table>
${notes && h.notes ? `<h2>${esc(w.notesHead)}</h2><p class="note">${esc(h.notes)}</p>` : ''}
${h.channel ? `<h2>${esc(w.channelHead)}</h2><p>${esc(w.channelSays)} <b>${esc(h.channel.name)}</b></p>` : ''}
<p class="soft">${esc(w.foot)}</p>`
  show(w.title + ' ' + h.name, body)
}

export function printWallet(h: any, w: Words, notes: boolean) {
  const meet = (k: string, label: string) => h.meet?.[k]?.name || h.meet?.[k]?.where ? `<div><b>${esc(label)}:</b> ${esc(where(h.meet[k]))}</div>` : ''
  const call = (h.call || []).slice(0, 3).map((c: any) => `<div>${esc(c.name)} ${esc(c.phone)}</div>`).join('')
  const cards = (h.members || []).filter((m: any) => m.kind !== 'pet').map((m: any) => `<div class="wc"><div class="t">${esc(h.name)} · ${esc(m.name)}</div>
${meet('near', w.near)}${meet('neighborhood', w.neighborhood)}${meet('away', w.away)}
${call ? `<div><b>${esc(w.callHead)}:</b></div>${call}` : ''}${m.phone ? `<div><b>${esc(w.phone)}:</b> ${esc(m.phone)}</div>` : ''}
${notes && m.notes ? `<div class="note"><b>${esc(w.notes)}:</b> ${esc(m.notes)}</div>` : ''}${h.channel ? `<div><b>${esc(w.channelHead)}:</b> ${esc(h.channel.name)}</div>` : ''}</div>`).join('')
  show(w.walletTitle + ' ' + h.name, `<div class="cards">${cards}</div><p class="soft">${esc(w.cut)}</p>`)
}

export function printJoin(card: any, w: Words) {
  const ch = card.channel || {}
  const body = `<div class="cards join"><div class="wc" style="height:auto;min-height:54mm"><div class="t">${esc(card.household)} · ${esc(card.person)}</div>
<div class="qr">${card.qr}<div><b>${esc(w.joinStep)}</b><br>${esc(w.joinHow)}<br><span class="soft">${esc(w.until)} ${esc(new Date(card.until * 1000).toLocaleDateString())}</span></div></div></div>
${ch.meshtastic_qr ? `<div class="wc" style="height:auto;min-height:54mm"><div class="t">${esc(w.radioStep)}: ${esc(ch.name)}</div><div class="qr">${ch.meshtastic_qr}<div>${esc(w.radioHow)}</div></div></div>` : ''}
${ch.meshcore_qr ? `<div class="wc" style="height:auto;min-height:54mm"><div class="t">${esc(w.meshcoreStep)}: ${esc(ch.name)}</div><div class="qr">${ch.meshcore_qr}<div>${esc(w.meshcoreHow)}</div></div></div>` : ''}</div>
<p class="soft">${esc(w.secret)}</p>`
  show(w.joinTitle + ' ' + card.person, body)
}
