// Aircraft (ADS-B, ACARS, VDL2, HFDL) and ships (AIS) tabs of the Data panel
import { $, api, esc, h, toast } from './util.js';

const add = (box, ...kids) => box.append(...kids.filter(k => k != null && k !== false));
const ago = t => { const s = Math.max(0, Date.now() / 1000 - t); return s < 60 ? `${s | 0}s` : s < 3600 ? `${(s / 60) | 0}m` : `${(s / 3600).toFixed(1)}h`; };
const utc = t => new Date(t * 1000).toISOString().slice(11, 19);
const kmFrom = (loc, lat, lon) => {
  if (loc?.lat == null || lat == null) return null;
  const r = Math.PI / 180, a = Math.sin((lat - loc.lat) * r / 2) ** 2 + Math.cos(loc.lat * r) * Math.cos(lat * r) * Math.sin((lon - loc.lon) * r / 2) ** 2;
  return 12742 * Math.asin(Math.min(1, Math.sqrt(a)));
};
const mi = km => km == null ? '' : `${(km * 0.621).toFixed(km < 16 ? 1 : 0)} mi`;
const PLANE = '<path d="M12 2c.8 0 1.3.9 1.3 2v5.2l7.7 4.6v2l-7.7-2.4v4.4l2.2 1.7V21L12 20l-3.5 1v-1.5l2.2-1.7v-4.4L3 15.8v-2l7.7-4.6V4c0-1.1.5-2 1.3-2z"/>';
const SHIP = '<path d="M12 2l4 7v11l-4 2-4-2V9z"/>';
const SHIP_COL = t => t == null ? '#9fb3c0' : t >= 80 && t < 90 ? '#ef5b45' : t >= 70 && t < 80 ? '#5fd38d' : t >= 60 && t < 70 ? '#6fb7d9'
  : t === 30 ? '#f8ad2b' : t === 36 || t === 37 ? '#c7a5ff' : (t >= 50 && t < 60) || t === 31 || t === 32 || t === 52 ? '#fef5d9' : '#9fb3c0';
const ACTIVE_HINT = { STDC: 'Inmarsat STD-C (L-band)', AERO: 'Inmarsat Aero (L-band)', IRIDIUM: 'Iridium (1626 MHz)', ADSB: 'ADS-B on 1090 MHz', ACARS: 'ACARS', VDL2: 'VDL2 on 136.x MHz', HFDL: 'HFDL on HF', AIS: 'AIS on 161.975 / 162.025 MHz' };

export function initAirSea(p) {
  p.aircraft = []; p.airPos = []; p.airMsgs = []; p.ships = new Map(); p.monitor = { active: null };
  p.acRegion = localStorage.getItem('ss.acregion') || 'NA';
  p.hfdlBand = localStorage.getItem('ss.hfdlband') || '8.9 + 10 MHz';
}
export function loadAirSea(p, d) {
  p.aircraft = d.aircraft || []; p.airPos = d.air_pos || []; p.airMsgs = d.air_msgs || [];
  p.ships = new Map((d.ships || []).map(s => [s.mmsi, s])); p.monitor = d.monitor || { active: null };
}

// ---------------------------------------------------------------- live events
export function onAircraft(p, m) {
  p.aircraft = m.aircraft; if (p.monitor) p.monitor.info = m.info;
  if (p.visible('air')) { drawAircraft(p); renderAirList(p); renderMonitorLine(p); }
}
export function onAirMsg(p, m) {
  p.airMsgs.push(m); if (p.airMsgs.length > 600) p.airMsgs.splice(0, 100);
  if (m.lat != null) {
    const key = m.hex || m.flight || m.reg;
    let x = p.airPos.find(a => (a.hex || a.flight || a.reg) === key);
    if (!x) { x = { trail: [] }; p.airPos.push(x); }
    Object.assign(x, { hex: m.hex, flight: m.flight, reg: m.reg, lat: m.lat, lon: m.lon, alt: m.alt, src: m.src, t: m.t });
    x.trail.push([m.lat, m.lon, m.alt || 0, m.t]);
  }
  if (p.visible('air')) { renderAirMsgs(p); drawAircraft(p); renderMonitorLine(p); }
}
export function onShip(p, m) {
  p.ships.set(m.ship.mmsi, m.ship);
  if (p.visible('sea')) { drawShip(p, m.ship, true); renderShipList(p); renderMonitorLine(p); }
}
export function onMonitor(p, m) {
  p.monitor = m;
  renderBanner(p);
  if (p.visible('air') || p.visible('sea')) p.render(p.body);
}

// ---------------------------------------------------------------- radio take-over
async function startMonitor(p, kind, extra = {}) {
  try {
    toast(`Retuning the radio for ${ACTIVE_HINT[kind] || kind}…`);
    p.monitor = await api('/api/monitor', { json: { kind, cid: p.app.cid, ...extra } });
    renderBanner(p); p.render(p.body);
  } catch (e) { toast(e.message.replace(/^\d+ /, ''), true); }
}
export async function stopMonitor(p) {
  try { p.monitor = await api('/api/monitor', { method: 'DELETE' }); renderBanner(p); if (p.body?.isConnected && p.app.panel === 'data') p.render(p.body); }
  catch (e) { toast(e.message, true); }
}
export function renderBanner(p) {
  const b = $('#monitorBanner'); if (!b) return;
  const m = p.monitor || {};
  b.hidden = !m.active;
  if (m.active) {
    b.querySelector('.txt').textContent = `${m.label} is using the radio · ${(m.center / 1e6).toFixed(3)} MHz`;
  }
}
function monitorButtons(p, kinds) {
  const m = p.monitor || {};
  return h('div', { class: 'filters' },
    ...kinds.map(([k, label, extra]) => h('button', { class: 'chip' + (m.active === k ? ' on' : ''), onclick: () => startMonitor(p, k, extra ? extra() : {}) }, label)),
    m.active ? h('button', { class: 'chip stop', onclick: () => stopMonitor(p) }, '■ Stop, give the radio back') : null);
}
function renderMonitorLine(p) {
  const el = $('#monLine'); if (!el) return;
  const m = p.monitor || {}, i = m.info || {};
  if (!m.active) { el.textContent = 'Nothing running. Starting one retunes the radio; Stop puts it back where it was.'; return; }
  const bits = [`${m.label} running since ${new Date(m.since * 1000).toLocaleTimeString()}`];
  if (m.channels?.length) bits.push(`${m.channels.length} channel${m.channels.length > 1 ? 's' : ''}: ${m.channels.map(c => typeof c === 'number' && c > 1000 ? (c / 1000).toFixed(3) : c).join(', ')}`);
  if (i.aircraft != null) bits.push(`${i.aircraft} aircraft, ${i.with_pos} with position`);
  if (i.frames != null) bits.push(`${i.frames} frames`);
  if (m.active === 'AIS') bits.push(`${p.ships.size} ships`);
  if (i.ira != null) bits.push(`${i.ira} ring alerts, ${i.pager} pager, ${i.acars} ACARS`);
  if (i.snr != null) bits.push(`signal ${i.snr} dB SNR`);
  if (i.lock) bits.push(`frames ${i.lock === 'SYNCED' ? 'locked' : 'searching'}`);
  if (i.messages != null) bits.push(`${i.messages} messages`);
  if (i.bursts != null) bits.push(`${i.bursts} bursts`);
  if (m.errors?.length && !m.running) bits.push(`stopped: ${m.errors.slice(-1)[0]}`);
  el.textContent = bits.join(' · ');
}
function missing(p, tool) {
  return p.tools && !p.tools[tool] ? h('p', { class: 'note err' }, `${tool} is not installed on the receiver yet. Re-run install.sh to build it.`) : null;
}
function initMap(p, sel, kind, zoom) {
  const loc = p.app.location || {};
  p.initMap(sel, kind, loc.lat != null ? [loc.lat, loc.lon] : [39.0, -76.6], zoom);
}

// ---------------------------------------------------------------- aircraft tab
export function renderAir(p, box) {
  add(box,
    h('p', { class: 'hint' }, 'These take over the radio: it retunes to that band until you press Stop.'),
    monitorButtons(p, [['ADSB', 'ADS-B 1090'],
      ['ACARS', 'ACARS', () => ({ region: p.acRegion })], ['VDL2', 'VDL2'], ['HFDL', 'HFDL (HF)', () => ({ band: p.hfdlBand })]]),
    h('div', { class: 'row tight' },
      h('label', {}, 'ACARS region'), h('select', { onchange: e => { p.acRegion = e.target.value; localStorage.setItem('ss.acregion', p.acRegion); } },
        ...[['NA', 'North America (131.550…)'], ['EU', 'Europe (131.725…)']].map(([v, t]) => h('option', { value: v, selected: p.acRegion === v ? '' : null }, t))),
      h('label', {}, 'HFDL band'), h('select', { onchange: e => { p.hfdlBand = e.target.value; localStorage.setItem('ss.hfdlband', p.hfdlBand); } },
        ...['5 MHz', '6.5 MHz', '8.9 MHz', '8.9 + 10 MHz', '10 MHz', '11.3 MHz', '13.3 MHz', '17.9 MHz', '21.9 MHz'].map(v => h('option', { value: v, selected: p.hfdlBand === v ? '' : null }, v)))),
    p.monitor?.active === 'ADSB' ? missing(p, 'readsb') : null,
    p.monitor?.active === 'VDL2' ? missing(p, 'dumpvdl2') : null,
    p.monitor?.active === 'HFDL' ? missing(p, 'dumphfdl') : null,
    h('p', { class: 'hint', id: 'monLine' }),
    h('div', { class: 'map air-map', id: 'airMap' }),
    h('h4', {}, 'Aircraft'), h('div', { class: 'wsjt-table' }, h('table', {}, h('thead', {}, h('tr', {}, ...['Flight', 'Hex', 'Alt ft', 'Speed', 'Dist', 'Seen'].map(x => h('th', {}, x)))), h('tbody', { id: 'airBody' }))),
    h('h4', {}, 'Messages (ACARS · VDL2 · HFDL)'), h('div', { class: 'list', id: 'airMsgs' }));
  initMap(p, '#airMap', 'air', 8);
  p.airPlanes = new Map();
  drawAircraft(p); renderAirList(p); renderAirMsgs(p); renderMonitorLine(p);
}
function planeIcon(track, col, label) {
  return L.divIcon({ className: '', iconAnchor: [11, 11], iconSize: null,
    html: `<div class="ac-pin"><svg viewBox="0 0 24 24" style="transform:rotate(${track || 0}deg);fill:${col}">${PLANE}</svg><span class="cs">${esc(label)}</span></div>` });
}
function drawAircraft(p) {
  if (!p.airMap) return;
  const seen = new Set();
  const all = [...p.aircraft.filter(a => a.lat != null).map(a => ({ ...a, key: 'a' + a.hex })),
    ...p.airPos.filter(a => Date.now() / 1000 - a.t < 3600).map(a => ({ ...a, key: 'm' + (a.hex || a.flight || a.reg) }))];
  for (const a of all) {
    seen.add(a.key);
    const col = a.src === 'adsb' || !a.src ? (a.emergency && a.emergency !== 'none' ? '#ef5b45' : '#e6b54f') : a.src === 'hfdl' ? '#c7a5ff' : '#6fb7d9';
    const label = `${a.flight || a.reg || a.hex}${a.alt ? ' ' + Math.round(a.alt / 100) : ''}`;
    let mk = p.airPlanes.get(a.key);
    if (!mk) {
      mk = { m: L.marker([a.lat, a.lon], { icon: planeIcon(a.track, col, label) }).addTo(p.airLayer), t: null };
      p.airPlanes.set(a.key, mk);
    } else { mk.m.setLatLng([a.lat, a.lon]); mk.m.setIcon(planeIcon(a.track, col, label)); }
    const tr = (a.trail || []).map(x => [x[0], x[1]]);
    if (tr.length > 1) { if (mk.t) mk.t.setLatLngs(tr); else mk.t = L.polyline(tr, { color: col, weight: 1.5, opacity: .6 }).addTo(p.airLayer); }
    mk.m.bindPopup(`<b class="pop-call">${esc(a.flight || a.reg || a.hex)}</b><br>${[a.hex && `ICAO ${esc(a.hex.toUpperCase())}`, a.reg && esc(a.reg),
      a.type && esc(a.type), a.alt != null && `${a.alt} ft`, a.gs != null && `${Math.round(a.gs)} kt`, a.track != null && `${Math.round(a.track)}°`,
      a.vrate && `${a.vrate > 0 ? '+' : ''}${a.vrate} fpm`, a.squawk && `squawk ${esc(a.squawk)}`, mi(kmFrom(p.app.location, a.lat, a.lon))].filter(Boolean).join(' · ')}`
      + `<br><small>${a.src === 'adsb' || !a.src ? 'ADS-B' : esc(a.src.toUpperCase()) + ' position report'}</small>`);
  }
  for (const [k, mk] of p.airPlanes) if (!seen.has(k)) { p.airLayer.removeLayer(mk.m); if (mk.t) p.airLayer.removeLayer(mk.t); p.airPlanes.delete(k); }
}
function renderAirList(p) {
  const tb = $('#airBody'); if (!tb) return;
  const loc = p.app.location;
  const rows = p.aircraft.map(a => ({ ...a, km: kmFrom(loc, a.lat, a.lon) })).sort((a, b) => (a.km ?? 1e9) - (b.km ?? 1e9)).slice(0, 150);
  tb.innerHTML = '';
  for (const a of rows) {
    tb.append(h('tr', { class: a.emergency && a.emergency !== 'none' ? 'me' : '', onclick: () => {
      const mk = p.airPlanes.get('a' + a.hex); if (mk && p.airMap) { p.airMap.setView(mk.m.getLatLng(), 10); mk.m.openPopup(); }
    } }, h('td', {}, a.flight || '—'), h('td', {}, a.hex.toUpperCase()), h('td', {}, a.ground ? 'ground' : a.alt ?? ''),
    h('td', {}, a.gs != null ? `${Math.round(a.gs)} kt` : ''), h('td', {}, mi(a.km)), h('td', {}, `${Math.round(a.seen)}s`)));
  }
  if (!rows.length) tb.append(h('tr', {}, h('td', { colspan: 6 }, p.monitor?.active === 'ADSB' ? 'Listening… aircraft appear within a few seconds of being heard.' : 'Start ADS-B to see aircraft.')));
}
function renderAirMsgs(p) {
  const box = $('#airMsgs'); if (!box) return;
  box.innerHTML = '';
  for (const m of p.airMsgs.slice(-60).reverse()) {
    box.append(h('div', { class: 'item' },
      h('span', { class: 'badge ' + (m.src === 'acars' ? 'rb' : m.src === 'hfdl' ? 'dig' : 'bi') }, (m.src || '').toUpperCase()),
      h('span', { class: 'nm' }, [m.flight, m.reg, m.hex && !m.reg ? m.hex.toUpperCase() : null].filter(Boolean).join(' · ') || (m.ground ? `ground ${m.ground}` : '—')),
      h('span', { class: 'hint' }, utc(m.t)),
      h('div', { class: 'meta' },
        m.label ? h('span', { class: 'badge' }, `${m.label}${m.label_text ? ' ' + m.label_text : ''}`) : null,
        m.msg_type ? h('span', {}, m.msg_type) : null,
        m.freq ? h('span', {}, `${(m.freq / 1e6).toFixed(3)} MHz`) : null,
        m.lat != null ? h('span', {}, `📍 ${m.lat.toFixed(3)}, ${m.lon.toFixed(3)}`) : null,
        m.text ? h('span', { class: 'msgtext' }, m.text.slice(0, 400)) : null)));
  }
  if (!p.airMsgs.length) box.append(h('p', {}, 'No messages yet. Start ACARS, VDL2 or HFDL.'));
}

// ---------------------------------------------------------------- ships tab
export function renderSea(p, box) {
  add(box,
    h('p', { class: 'hint' }, 'AIS takes over the radio (161.975 and 162.025 MHz) until you press Stop.'),
    monitorButtons(p, [['AIS', 'AIS ships']]),
    h('p', { class: 'hint', id: 'monLine' }),
    h('div', { class: 'map air-map', id: 'seaMap' }),
    h('div', { class: 'row tight' }, h('input', { id: 'shipSearch', placeholder: 'Find a ship or MMSI', oninput: () => renderShipList(p) }), h('span', { class: 'hint', id: 'shipCount' })),
    h('div', { class: 'list', id: 'shipList' }));
  initMap(p, '#seaMap', 'sea', 10);
  for (const s of p.ships.values()) drawShip(p, s, false);
  renderShipList(p); renderMonitorLine(p);
}
function shipIcon(s, flash) {
  const dir = s.heading ?? s.cog;
  const col = s.aton ? '#f8ad2b' : s.base ? '#9fb3c0' : SHIP_COL(s.ship_type);
  const shape = s.aton ? '<path d="M12 3l7 9-7 9-7-9z"/>' : s.base ? '<rect x="6" y="6" width="12" height="12"/>' : SHIP;
  return L.divIcon({ className: '', iconAnchor: [9, 9], iconSize: null,
    html: `<div class="ship-pin${flash ? ' flash' : ''}"><svg viewBox="0 0 24 24" style="transform:rotate(${dir != null && !s.aton && !s.base ? dir : 0}deg);fill:${col}">${shape}</svg>`
      + `<span class="cs">${esc(s.name || s.mmsi)}</span></div>` });
}
function drawShip(p, s, flash) {
  if (!p.seaMap || s.lat == null) return;
  p.seaMarks ||= new Map();
  let mk = p.seaMarks.get(s.mmsi);
  if (!mk) { mk = { m: L.marker([s.lat, s.lon], { icon: shipIcon(s, flash) }).addTo(p.seaLayer), t: null }; p.seaMarks.set(s.mmsi, mk); }
  else { mk.m.setLatLng([s.lat, s.lon]); mk.m.setIcon(shipIcon(s, flash)); }
  if (s.track?.length > 1) {
    const tr = s.track.map(x => [x[0], x[1]]);
    if (mk.t) mk.t.setLatLngs(tr); else mk.t = L.polyline(tr, { color: '#6fb7d9', weight: 1.5, opacity: .6 }).addTo(p.seaLayer);
  }
  mk.m.bindPopup(() => shipPopup(p, p.ships.get(s.mmsi) || s));
}
function shipType(t) {
  if (t == null) return '';
  const sp = { 30: 'Fishing', 31: 'Towing', 32: 'Towing', 33: 'Dredging', 34: 'Diving', 35: 'Military', 36: 'Sailing', 37: 'Pleasure craft',
    50: 'Pilot', 51: 'Search & rescue', 52: 'Tug', 53: 'Port tender', 54: 'Anti-pollution', 55: 'Law enforcement', 58: 'Medical' };
  return sp[t] || { 2: 'WIG', 4: 'High-speed craft', 6: 'Passenger', 7: 'Cargo', 8: 'Tanker', 9: 'Other' }[Math.floor(t / 10)] || '';
}
function shipPopup(p, s) {
  const rows = [shipType(s.ship_type), s.callsign && `call ${esc(s.callsign)}`, s.sog != null && `${s.sog} kn`, s.cog != null && `course ${s.cog}°`,
    s.status, s.length && `${s.length}×${s.beam} m`, s.draught && `draught ${s.draught} m`, s.destination && `→ ${esc(s.destination)}`,
    s.eta && `ETA ${s.eta}`, mi(kmFrom(p.app.location, s.lat, s.lon))].filter(Boolean);
  return `<b class="pop-call">${esc(s.name || 'MMSI ' + s.mmsi)}</b> <small>${s.mmsi}</small><br>${rows.join(' · ')}<br><small>${s.count} msgs · ${ago(s.last)} ago`
    + `${s.class_b ? ' · class B' : ''}${s.aton ? ' · aid to navigation' : ''}${s.base ? ' · base station' : ''}</small>`;
}
function renderShipList(p) {
  const box = $('#shipList'); if (!box) return;
  const q = ($('#shipSearch')?.value || '').trim().toUpperCase();
  const loc = p.app.location;
  const list = [...p.ships.values()].filter(s => !q || String(s.mmsi).includes(q) || (s.name || '').includes(q)).sort((a, b) => b.last - a.last).slice(0, 100);
  $('#shipCount').textContent = `${p.ships.size} ships`;
  box.innerHTML = '';
  for (const s of list) {
    box.append(h('div', { class: 'item', onclick: () => { const mk = p.seaMarks?.get(s.mmsi); if (mk && p.seaMap) { p.seaMap.setView(mk.m.getLatLng(), 13); mk.m.openPopup(); } } },
      h('span', { class: 'aprs-ic', style: { color: SHIP_COL(s.ship_type) } }, s.aton ? '◆' : '⛴'),
      h('span', { class: 'nm' }, s.name || `MMSI ${s.mmsi}`), h('span', { class: 'hint' }, ago(s.last)),
      h('div', { class: 'meta' }, h('span', {}, shipType(s.ship_type) || (s.class_b ? 'Class B' : '')),
        s.sog != null ? h('span', {}, `${s.sog} kn`) : null, s.destination ? h('span', {}, `→ ${s.destination}`) : null,
        h('span', {}, mi(kmFrom(loc, s.lat, s.lon))))));
  }
  if (!list.length) box.append(h('p', {}, p.monitor?.active === 'AIS' ? 'Listening… ships report every few seconds to a few minutes.' : 'Start AIS to see ships.'));
}

// ---------------------------------------------------------------- SATCOM tab
export function loadSat(p, d) { p.satMsgs = d.sat_msgs || []; p.iridium = d.iridium || {}; }
export function onSatMsg(p, m) {
  (p.satMsgs ||= []).push(m); if (p.satMsgs.length > 500) p.satMsgs.splice(0, 100);
  if (p.visible('sat')) { renderSatMsgs(p); renderMonitorLine(p); }
}
export function onIridium(p, m) {
  (p.iridium ||= {})[m.key] = m.item;
  if (p.visible('sat')) { drawIridium(p, m.key, m.item); renderMonitorLine(p); }
}
export function renderSat(p, box) {
  const m = p.monitor || {};
  const inm = m.active === 'STDC' || m.active === 'AERO';
  p.aeroRate ||= localStorage.getItem('ss.aerorate') || '600';
  add(box,
    h('p', { class: 'note' }, 'SATCOM needs an L-band patch antenna and a low-noise amplifier (LNA) for 1.5–1.6 GHz; the LNA is powered by the radio's bias tee or, for radios without one (like the NESDR SMArt), a bias-tee injector. These take over the radio until you press Stop.'),
    monitorButtons(p, [['STDC', 'Inmarsat STD-C'], ['AERO', 'Inmarsat Aero', () => ({ variant: p.aeroRate })], ['IRIDIUM', 'Iridium']]),
    h('div', { class: 'row tight' }, h('label', {}, 'Aero channel rate'),
      h('select', { onchange: e => { p.aeroRate = e.target.value; localStorage.setItem('ss.aerorate', p.aeroRate); } },
        ...[['600', '600 bps (P-channel, most common)'], ['1200', '1200 bps'], ['10500', '10.5 kbps']].map(([v, t]) => h('option', { value: v, selected: p.aeroRate === v ? '' : null }, t)))),
    m.active && !p.tools?.[m.active === 'IRIDIUM' ? 'iridium' : 'satdump'] ? h('p', { class: 'note err' },
      `${m.active === 'IRIDIUM' ? 'gr-iridium / iridium-toolkit' : 'SatDump'} is not installed on the receiver yet. Re-run install.sh to build it.`) : null,
    inm ? h('p', { class: 'hint' }, `Click the ${m.active === 'STDC' ? 'STD-C' : 'Aero'} signal you want on the waterfall: the decoder follows the receiver. `
      + (m.active === 'STDC' ? 'STD-C carriers are continuous, about 2.5 kHz wide.' : 'Aero P-channels are narrow continuous carriers.')) : null,
    h('p', { class: 'hint', id: 'monLine' }),
    m.active === 'IRIDIUM' || Object.keys(p.iridium || {}).length ? h('div', { class: 'map air-map', id: 'satMap' }) : null,
    h('h4', {}, 'Messages'), h('div', { class: 'list', id: 'satMsgs' }));
  if ($('#satMap')) {
    p.initMap('#satMap', 'sat', [30, -40], 2);
    for (const [k, x] of Object.entries(p.iridium || {})) drawIridium(p, k, x);
  }
  renderSatMsgs(p); renderMonitorLine(p);
}
function drawIridium(p, key, x) {
  if (!p.satMap) return;
  let mk = p.satMarks.get(key);
  if (x.beam_pos) {
    if (!mk) { mk = { m: L.circleMarker([x.lat, x.lon], { radius: 4, color: '#6fb7d9', fillOpacity: .4, weight: 1 }).addTo(p.satLayer) }; p.satMarks.set(key, mk); }
    else mk.m.setLatLng([x.lat, x.lon]);
    mk.m.bindTooltip(`Iridium ${x.sat} beam ${x.beam}`);
    return;
  }
  const icon = L.divIcon({ className: '', iconAnchor: [9, 9], iconSize: null,
    html: `<div class="ac-pin"><span style="font-size:16px">🛰️</span><span class="cs">IRI ${x.sat}</span></div>` });
  if (!mk) { mk = { m: L.marker([x.lat, x.lon], { icon }).addTo(p.satLayer), t: null }; p.satMarks.set(key, mk); }
  else mk.m.setLatLng([x.lat, x.lon]);
  const tr = (x.track || []).map(q => [q[0], q[1]]);
  if (tr.length > 1) { if (mk.t) mk.t.setLatLngs(tr); else mk.t = L.polyline(tr, { color: '#e6b54f', weight: 1.5, opacity: .7 }).addTo(p.satLayer); }
  mk.m.bindPopup(`<b class="pop-call">Iridium satellite ${x.sat}</b><br>${x.lat.toFixed(2)}, ${x.lon.toFixed(2)} · ${x.alt_km} km up<br><small>from its ring alerts</small>`);
}
function renderSatMsgs(p) {
  const box = $('#satMsgs'); if (!box) return;
  box.innerHTML = '';
  const list = (p.satMsgs || []).slice(-80).reverse();
  for (const m of list) {
    box.append(h('div', { class: 'item' },
      h('span', { class: 'badge ' + (m.src === 'stdc' ? 'rb' : m.src === 'aero' ? 'dig' : 'bi') }, m.src === 'stdc' ? 'STD-C' : (m.src || '').toUpperCase()),
      h('span', { class: 'nm' }, [m.title, m.flight, m.reg].filter(Boolean).join(' · ') || '—'),
      h('span', { class: 'hint' }, utc(m.t)),
      h('div', { class: 'meta' }, m.sat ? h('span', {}, m.sat) : null, m.les ? h('span', {}, m.les) : null,
        m.priority ? h('span', { class: 'badge' }, m.priority) : null, m.label ? h('span', { class: 'badge' }, m.label) : null,
        m.text ? h('span', { class: 'msgtext' }, m.text.slice(0, 1500)) : null)));
  }
  if (!list.length) box.append(h('p', {}, 'No SATCOM messages yet.'));
}
