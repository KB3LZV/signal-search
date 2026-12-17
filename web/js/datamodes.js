// Data modes panel: APRS map, FT8/FT4/JT65/JT9/WSPR/JS8 decodes, PSK31/RTTY text
import { initAirSea, loadAirSea, loadSat, onAircraft, onAirMsg, onIridium, onMonitor, onSatMsg, onShip, renderAir, renderSat, renderSea } from './airsea.js';
import { $, api, esc, fmtFreq, h, toast } from './util.js';

// dial frequencies (USB) for the weak-signal modes, and calling areas for the text modes
export const DATA_FREQS = {
  FT8: [['160m', 1.840], ['80m', 3.573], ['60m', 5.357], ['40m', 7.074], ['30m', 10.136], ['20m', 14.074], ['17m', 18.100], ['15m', 21.074], ['12m', 24.915], ['10m', 28.074], ['6m', 50.313], ['2m', 144.174]],
  FT4: [['80m', 3.575], ['40m', 7.0475], ['30m', 10.140], ['20m', 14.080], ['17m', 18.104], ['15m', 21.140], ['12m', 24.919], ['10m', 28.180], ['6m', 50.318]],
  JT65: [['80m', 3.570], ['40m', 7.076], ['30m', 10.138], ['20m', 14.076], ['17m', 18.102], ['15m', 21.076], ['10m', 28.076], ['6m', 50.310]],
  JT9: [['80m', 3.572], ['40m', 7.078], ['30m', 10.140], ['20m', 14.078], ['17m', 18.104], ['15m', 21.078], ['10m', 28.078]],
  WSPR: [['160m', 1.8366], ['80m', 3.5686], ['60m', 5.2872], ['40m', 7.0386], ['30m', 10.1387], ['20m', 14.0956], ['17m', 18.1046], ['15m', 21.0946], ['12m', 24.9246], ['10m', 28.1246], ['6m', 50.293]],
  JS8: [['80m', 3.578], ['40m', 7.078], ['30m', 10.130], ['20m', 14.078], ['17m', 18.104], ['15m', 21.078], ['10m', 28.078], ['6m', 50.318]],
  PSK31: [['80m', 3.5805], ['40m', 7.0705], ['30m', 10.1425], ['20m', 14.0705], ['17m', 18.1005], ['15m', 21.0705], ['10m', 28.1205]],
  RTTY: [['80m', 3.590], ['40m', 7.080], ['20m', 14.085], ['15m', 21.085], ['10m', 28.085]],
  APRS: [['N. America', 144.390], ['Europe', 144.800], ['Australia', 145.175], ['Japan', 144.660], ['ISS digi', 145.825]],
};
export const WSJT = ['FT8', 'FT4', 'JT65', 'JT9', 'WSPR', 'JS8'];
export const TEXT = ['PSK31', 'RTTY'];
export const DATA_MODES = [...WSJT, ...TEXT, 'APRS'];

// APRS primary-table symbols -> emoji (anything else gets a dot)
const SYM = { '>': '🚗', '<': '🏍️', '-': '🏠', 'y': '🏠', '_': '🌤️', 'W': '🌤️', 'k': '🛻', 'u': '🚚', 'v': '🚐', 'j': '🚙', 'R': '🚐', 'U': '🚌',
  '[': '🚶', 'b': '🚲', '^': '✈️', "'": '🛩️', 'X': '🚁', 'O': '🎈', 'Y': '⛵', 's': '🚤', 'C': '🛶', '=': '🚆', 'f': '🚒', 'a': '🚑', 'o': '🚓',
  '#': '📡', '&': '🌐', 'r': '📶', 'n': '📶', 'I': '🖥️', '+': '✚', 'h': '🏥', '/': '•', '!': '🚨', 'K': '🏫', ';': '⛺', 'p': '🐕', 'e': '🐎' };

const ago = t => { const s = Math.max(0, Date.now() / 1000 - t); return s < 60 ? `${s | 0}s` : s < 3600 ? `${(s / 60) | 0}m` : `${(s / 3600).toFixed(1)}h`; };
const kmFrom = (loc, lat, lon) => {
  if (loc?.lat == null || lat == null) return null;
  const r = Math.PI / 180, a = Math.sin((lat - loc.lat) * r / 2) ** 2 + Math.cos(loc.lat * r) * Math.cos(lat * r) * Math.sin((lon - loc.lon) * r / 2) ** 2;
  return 12742 * Math.asin(Math.min(1, Math.sqrt(a)));
};
const add = (box, ...kids) => box.append(...kids.filter(k => k != null && k !== false));
const utc = t => new Date(t * 1000).toISOString().slice(11, 19);

export class DataPanel {
  constructor(app) {
    this.app = app;
    this.tab = localStorage.getItem('ss.datatab') || 'aprs';
    this.stations = new Map(); this.packets = []; this.messages = []; this.decodes = []; this.text = {};
    this.aprsIs = {}; this.tools = {};
    this.filter = { cqOnly: false, mode: '' };
    this.loaded = false;
    initAirSea(this);
  }

  async load() {
    try {
      const d = await api('/api/data');
      this.stations = new Map(d.stations.map(s => [s.call, s]));
      this.packets = d.packets; this.messages = d.messages; this.decodes = d.wsjt; this.text = d.text;
      this.aprsIs = d.aprs_is; this.tools = d.tools; this.loaded = true;
      loadAirSea(this, d); loadSat(this, d);
    } catch (e) { toast('Could not load data-mode history: ' + e.message, true); }
  }

  // ------------------------------------------------------------ live updates
  onAprs(m) {
    this.stations.set(m.station.call, m.station);
    this.packets.push(m.pkt); if (this.packets.length > 500) this.packets.splice(0, 100);
    if (['message', 'bulletin', 'ack', 'rej'].includes(m.pkt.type)) this.messages.push(m.pkt);
    if (this.visible('aprs')) { this.plotStation(m.station, true); this.renderAprsLists(); }
  }
  onWsjt(m) {
    this.decodes.push(...m.decodes); if (this.decodes.length > 800) this.decodes.splice(0, 200);
    if (this.visible('wsjt')) { this.renderDecodes(); for (const d of m.decodes) this.plotGrid(d); }
  }
  onText(m) {
    this.text[m.vfo] = ((this.text[m.vfo] || '') + m.text).slice(-6000);
    if (this.visible('text')) { const pre = $('#txtOut'); if (pre && String(this.textVfo()) === String(m.vfo)) { pre.textContent = this.text[m.vfo]; pre.scrollTop = pre.scrollHeight; } }
  }
  onAircraft(m) { onAircraft(this, m); }
  onAirMsg(m) { onAirMsg(this, m); }
  onShip(m) { onShip(this, m); }
  onSatMsg(m) { onSatMsg(this, m); }
  onIridium(m) { onIridium(this, m); }
  onMonitor(m) { onMonitor(this, m); }
  visible(tab) { return this.app.panel === 'data' && this.tab === tab && this.body?.isConnected; }

  // ------------------------------------------------------------ rendering
  async render(body) {
    this.body = body;
    if (!this.loaded) await this.load();
    body.innerHTML = '';
    const tabs = h('div', { class: 'seg data-tabs' },
      ...[['aprs', 'APRS'], ['air', 'Aircraft'], ['sea', 'Ships'], ['sat', 'SATCOM'], ['wsjt', 'FT8 · WSPR · JS8'], ['text', 'PSK31 · RTTY']].map(([k, t]) =>
        h('button', { class: this.tab === k ? 'on' : '', onclick: () => { this.tab = k; localStorage.setItem('ss.datatab', k); this.render(body); } }, t)));
    body.append(tabs);
    const box = h('div', { class: 'data-body' }); body.append(box);
    if (this.tab === 'aprs') this.renderAprs(box);
    else if (this.tab === 'wsjt') this.renderWsjt(box);
    else if (this.tab === 'air') renderAir(this, box);
    else if (this.tab === 'sea') renderSea(this, box);
    else if (this.tab === 'sat') renderSat(this, box);
    else this.renderText(box);
  }

  tuneButtons(mode) {
    return h('div', { class: 'filters' }, ...DATA_FREQS[mode].map(([b, f]) =>
      h('button', { class: 'chip small', title: `${mode} ${f.toFixed(4)} MHz`, onclick: () => this.app.tune(f * 1e6, { mode }) }, b)));
  }
  missing(tool, pkg) {
    return this.tools && !this.tools[tool]
      ? h('p', { class: 'note err' }, `${tool} is not installed on the receiver. Re-run install.sh, or: sudo apt install ${pkg}`) : null;
  }

  // ---- APRS
  renderAprs(box) {
    const loc = this.app.location || {};
    const is = this.aprsIs || {};
    add(box,
      h('div', { class: 'row tight' },
        h('button', { class: 'btn gold', onclick: () => this.app.tune(144.39e6, { mode: 'APRS' }) }, 'Listen on 144.390'),
        h('button', { class: 'chip' + (is.enabled ? ' on' : ''), title: 'Also show stations heard by internet gateways near you (receive only)', onclick: () => this.toggleIs() },
          `Internet (APRS-IS)${is.enabled ? ' · ' + (is.status || '') : ''}`)),
      this.missing('direwolf', 'direwolf'),
      is.need_location && is.enabled ? h('p', { class: 'note' }, 'Set your location in Finder to use APRS-IS.') : null,
      this.tuneButtons('APRS'),
      h('div', { class: 'map aprs-map', id: 'aprsMap' }),
      h('div', { class: 'row tight' }, h('input', { id: 'aprsSearch', placeholder: 'Find a callsign', oninput: () => this.renderAprsLists() }),
        h('span', { class: 'hint', id: 'aprsCount' })),
      h('h4', {}, 'Stations'), h('div', { class: 'list', id: 'aprsList' }),
      h('h4', {}, 'Messages'), h('div', { class: 'list', id: 'aprsMsgs' }),
      h('h4', {}, 'Packet log'), h('pre', { class: 'digilog tall', id: 'aprsLog' }));
    this.initMap('#aprsMap', 'aprs', loc.lat != null ? [loc.lat, loc.lon] : [39.0, -76.6], 8);
    for (const s of this.stations.values()) this.plotStation(s, false);
    this.fitStations();
    this.renderAprsLists();
  }
  async toggleIs() {
    const on = !this.aprsIs.enabled;
    await api('/api/config', { json: { aprs: { is_enabled: on } } });
    this.aprsIs.enabled = on;
    if (on && (this.app.location || {}).lat == null) toast('Set your location in Finder first', true);
    setTimeout(async () => { await this.load(); if (this.visible('aprs')) this.render(this.body); }, 1500);
  }
  initMap(sel, kind, center, zoom) {
    const el = $(sel); if (!el || !window.L) return;
    const map = L.map(el, { zoomControl: true }).setView(center, zoom);
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 18, className: 'dark-tiles',
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>' }).addTo(map);
    const loc = this.app.location || {};
    if (loc.lat != null) L.marker([loc.lat, loc.lon], { icon: L.divIcon({ className: '', html: '<div class="home-pin"></div>', iconSize: [22, 22] }) }).addTo(map);
    this[kind + 'Map'] = map; this[kind + 'Marks'] = new Map();
    this[kind + 'Layer'] = L.layerGroup().addTo(map);
    setTimeout(() => map.invalidateSize(), 250);
  }
  plotStation(s, flash) {
    if (!this.aprsMap || s.lat == null) return;
    const ic = s.table === '/' || !s.table ? (SYM[s.code] || '•') : (s.code === '_' ? '🌤️' : s.code === '#' ? '📡' : s.code === '&' ? '🌐' : '◆');
    const rf = s.source === 'rf';
    const html = `<div class="aprs-pin${rf ? ' rf' : ''}${flash ? ' flash' : ''}"><span class="ic">${ic}</span><span class="cs">${esc(s.call)}</span></div>`;
    const icon = L.divIcon({ className: '', html, iconSize: null, iconAnchor: [12, 12] });
    let mk = this.aprsMarks.get(s.call);
    if (!mk) {
      mk = { m: L.marker([s.lat, s.lon], { icon }).addTo(this.aprsLayer), t: null };
      this.aprsMarks.set(s.call, mk);
    } else { mk.m.setLatLng([s.lat, s.lon]); mk.m.setIcon(icon); }
    if (s.track?.length > 1) {
      const pts = s.track.map(p => [p[0], p[1]]);
      if (mk.t) mk.t.setLatLngs(pts); else mk.t = L.polyline(pts, { color: rf ? '#e6b54f' : '#6fb7d9', weight: 2, opacity: .7 }).addTo(this.aprsLayer);
    }
    mk.m.bindPopup(() => this.stationPopup(this.stations.get(s.call) || s));
  }
  stationPopup(s) {
    const w = s.weather || {};
    const km = kmFrom(this.app.location, s.lat, s.lon);
    const rows = [
      s.speed_kmh != null ? `${Math.round(s.speed_kmh * 0.621)} mph · course ${s.course ?? '—'}°` : '',
      s.alt_m != null ? `alt ${Math.round(s.alt_m * 3.281)} ft` : '',
      km != null ? `${(km * 0.621).toFixed(1)} mi away` : '',
      w.temp_f != null ? `${w.temp_f}°F` : '', w.humidity != null ? `${w.humidity}% RH` : '',
      w.wind_mph != null ? `wind ${w.wind_dir ?? ''}° ${w.wind_mph} mph${w.gust_mph ? ` g${w.gust_mph}` : ''}` : '',
      w.pressure_mb != null ? `${w.pressure_mb} mb` : '', w.rain_1h_in ? `rain ${w.rain_1h_in}" /1h` : '',
    ].filter(Boolean);
    return `<b class="pop-call">${esc(s.call)}</b>${s.object ? ` <small>object by ${esc(s.owner)}</small>` : ''}<br>`
      + `${rows.map(esc).join(' · ')}${rows.length ? '<br>' : ''}`
      + `${s.comment ? `<i>${esc(s.comment)}</i><br>` : ''}${s.status ? `<i>${esc(s.status)}</i><br>` : ''}`
      + `<small>${s.source === 'rf' ? 'heard on RF' : 'via internet'} · ${ago(s.last)} ago · ${s.count} pkt${s.path ? ' · ' + esc(s.path) : ''}</small>`;
  }
  fitStations() {
    const pts = [...this.stations.values()].filter(s => s.lat != null).map(s => [s.lat, s.lon]);
    if (pts.length > 1 && this.aprsMap) this.aprsMap.fitBounds(pts, { padding: [24, 24], maxZoom: 11 });
  }
  renderAprsLists() {
    const q = ($('#aprsSearch')?.value || '').trim().toUpperCase();
    const list = $('#aprsList'); if (!list) return;
    const loc = this.app.location;
    const st = [...this.stations.values()].filter(s => !q || s.call.includes(q)).sort((a, b) => b.last - a.last).slice(0, 80);
    $('#aprsCount').textContent = `${this.stations.size} stations`;
    list.innerHTML = '';
    for (const s of st) {
      const km = kmFrom(loc, s.lat, s.lon);
      list.append(h('div', { class: 'item', onclick: () => { if (s.lat != null && this.aprsMap) { this.aprsMap.setView([s.lat, s.lon], 13); this.aprsMarks.get(s.call)?.m.openPopup(); } } },
        h('span', { class: 'aprs-ic' }, s.table === '/' || !s.table ? (SYM[s.code] || '•') : '◆'),
        h('span', { class: 'nm' }, s.call),
        h('span', { class: 'hint' }, ago(s.last)),
        h('div', { class: 'meta' },
          h('span', { class: 'badge ' + (s.source === 'rf' ? 'rb' : 'bi') }, s.source === 'rf' ? 'RF' : 'NET'),
          km != null ? h('span', {}, `${(km * 0.621).toFixed(1)} mi`) : null,
          s.speed_kmh ? h('span', {}, `${Math.round(s.speed_kmh * 0.621)} mph`) : null,
          s.weather?.temp_f != null ? h('span', {}, `${s.weather.temp_f}°F`) : null,
          h('span', {}, (s.comment || s.status || '').slice(0, 60)))));
    }
    const msgs = $('#aprsMsgs'); msgs.innerHTML = '';
    for (const m of this.messages.slice(-30).reverse()) {
      msgs.append(h('div', { class: 'item' }, h('span', { class: 'badge' }, m.type), h('span', { class: 'nm' }, `${m.src} → ${m.to || ''}`),
        h('span', { class: 'hint' }, ago(m.t)), h('div', { class: 'meta' }, m.text || (m.msgno ? `#${m.msgno}` : ''))));
    }
    if (!this.messages.length) msgs.append(h('p', {}, 'No messages heard yet.'));
    const log = $('#aprsLog');
    log.textContent = this.packets.slice(-120).map(p => `${utc(p.t)} ${p.source === 'rf' ? 'RF ' : 'NET'} ${p.raw}`).join('\n');
    log.scrollTop = log.scrollHeight;
  }

  // ---- WSJT
  renderWsjt(box) {
    const v = this.app.active();
    const mode = v && WSJT.includes(v.mode) ? v.mode : 'FT8';
    add(box,
      h('div', { class: 'filters' }, ...WSJT.map(m => h('button', { class: 'chip' + (v?.mode === m ? ' on' : ''), onclick: () => {
        const f = v && WSJT.includes(v.mode) ? null : DATA_FREQS[m].find(x => x[0] === '20m')?.[1];
        this.app.tune(f ? f * 1e6 : v.freq, { mode: m }); setTimeout(() => this.render(this.body), 300);
      } }, m))),
      this.missing(mode === 'WSPR' ? 'wsprd' : mode === 'JS8' ? 'js8' : 'jt9', mode === 'JS8' ? 'js8call' : 'wsjtx'),
      h('p', { class: 'hint' }, `Tune to a ${mode} dial frequency below. Decodes appear at the end of every ${mode === 'WSPR' ? '2-minute' : ['JT65', 'JT9'].includes(mode) ? 'minute' : mode === 'FT4' ? '7.5-second' : '15-second'} slot; the receiver's clock must be right (NTP).`),
      this.tuneButtons(mode),
      h('div', { class: 'map wsjt-map', id: 'wsjtMap' }),
      h('div', { class: 'row tight' },
        h('button', { class: 'chip small' + (this.filter.cqOnly ? ' on' : ''), onclick: e => { this.filter.cqOnly = !this.filter.cqOnly; e.target.classList.toggle('on'); this.renderDecodes(); } }, 'CQ only'),
        h('button', { class: 'chip small', onclick: () => { this.decodes = []; this.renderDecodes(); this.wsjtLayer?.clearLayers(); } }, 'Clear'),
        h('span', { class: 'hint', id: 'wsjtInfo' })),
      h('div', { class: 'wsjt-table' }, h('table', {}, h('thead', {}, h('tr', {}, ...['UTC', 'dB', 'DT', 'Freq', 'Message', 'Dist'].map(x => h('th', {}, x)))), h('tbody', { id: 'wsjtBody' }))));
    const loc = this.app.location || {};
    this.initMap('#wsjtMap', 'wsjt', loc.lat != null ? [loc.lat, loc.lon] : [30, -40], 2);
    for (const d of this.decodes.slice(-300)) this.plotGrid(d);
    this.renderDecodes();
  }
  plotGrid(d) {
    if (!this.wsjtMap || d.lat == null) return;
    const key = d.call;
    const col = d.cq ? '#5fd38d' : d.mode === 'WSPR' ? '#c7a5ff' : '#e6b54f';
    let m = this.wsjtMarks.get(key);
    if (m) { m.setLatLng([d.lat, d.lon]); m.setStyle({ color: col, fillColor: col }); }
    else { m = L.circleMarker([d.lat, d.lon], { radius: 5, color: col, fillColor: col, fillOpacity: .7, weight: 1 }).addTo(this.wsjtLayer); this.wsjtMarks.set(key, m); }
    const km = kmFrom(this.app.location, d.lat, d.lon);
    m.bindTooltip(`${esc(d.call)} ${esc(d.grid || '')} · ${d.snr} dB${km != null ? ` · ${Math.round(km * 0.621)} mi` : ''}`);
  }
  renderDecodes() {
    const tb = $('#wsjtBody'); if (!tb) return;
    const me = (this.app.config?.station?.callsign || '').toUpperCase();
    const rows = this.decodes.filter(d => !this.filter.cqOnly || d.cq).slice(-200).reverse();
    tb.innerHTML = '';
    for (const d of rows) {
      const km = kmFrom(this.app.location, d.lat, d.lon);
      const mine = me && d.msg.toUpperCase().split(/\s+/).includes(me);
      tb.append(h('tr', { class: (d.cq ? 'cq' : '') + (mine ? ' me' : '') },
      h('td', {}, utc(d.t)), h('td', {}, String(d.snr)), h('td', {}, d.dt.toFixed(1)), h('td', {}, d.mode === 'WSPR' ? fmtFreq(d.freq, 6) : String(d.df)),
      h('td', { class: 'msg' }, d.msg), h('td', {}, km != null ? `${Math.round(km * 0.621)} mi` : '')));
    }
    const last = this.decodes[this.decodes.length - 1];
    $('#wsjtInfo').textContent = `${this.decodes.length} decodes${last ? ` · last ${utc(last.t)}` : ''}`;
  }

  // ---- PSK31 / RTTY
  textVfo() {
    const v = this.app.active();
    return v && TEXT.includes(v.mode) ? v.id : (Object.keys(this.text).slice(-1)[0] || null);
  }
  renderText(box) {
    const v = this.app.active();
    const on = v && TEXT.includes(v.mode);
    add(box,
      h('div', { class: 'filters' }, ...TEXT.map(m => h('button', { class: 'chip' + (v?.mode === m ? ' on' : ''), onclick: () => {
        this.app.tune(on ? v.freq : DATA_FREQS[m].find(x => x[0] === '20m')[1] * 1e6, { mode: m }); setTimeout(() => this.render(this.body), 300);
      } }, m))),
      h('p', { class: 'hint' }, on ? 'Click right on a signal in the waterfall (PSK31: the single trace; RTTY: halfway between the two tones). Small tuning errors are tracked automatically.'
        : 'Pick PSK31 or RTTY, then click a signal in the waterfall.'),
      on ? this.tuneButtons(v.mode) : null,
      on && v.mode === 'RTTY' ? h('div', { class: 'row tight' },
        h('label', {}, 'Baud'), h('select', { onchange: e => this.app.vset({ rtty_baud: +e.target.value }) },
          ...[45.45, 50, 75, 100].map(b => h('option', { value: b, selected: Math.abs(v.rtty_baud - b) < 0.01 ? '' : null }, String(b)))),
        h('label', {}, 'Shift'), h('select', { onchange: e => this.app.vset({ rtty_shift: +e.target.value }) },
          ...[170, 200, 425, 450, 850].map(s => h('option', { value: s, selected: Math.abs(v.rtty_shift - s) < 1 ? '' : null }, `${s} Hz`))),
        h('button', { class: 'chip small' + (v.rtty_reverse ? ' on' : ''), onclick: () => this.app.vset({ rtty_reverse: !v.rtty_reverse }) }, 'Reverse')) : null,
      h('pre', { class: 'textout', id: 'txtOut' }, this.text[this.textVfo()] || ''),
      h('div', { class: 'row tight' }, h('button', { class: 'chip small', onclick: () => { this.text[this.textVfo()] = ''; $('#txtOut').textContent = ''; } }, 'Clear'),
        h('span', { class: 'hint', id: 'txtInfo' })));
    const pre = $('#txtOut'); pre.scrollTop = pre.scrollHeight;
  }
}
