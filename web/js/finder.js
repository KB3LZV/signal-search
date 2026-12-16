// Frequency Finder: location (manual / grid / map tap / GPS), RepeaterBook + RadioReference + reference
// channels, filters, map, and one-tap tuning.
import { $, api, esc, fmtFreq, h, toast } from './util.js';

const CATS = [
  ['all', 'All'], ['ham', 'Ham'], ['gmrs', 'GMRS'], ['fire', 'Fire / EMS'], ['law', 'Law'], ['interop', 'Interop'],
  ['emgmt', 'Emergency mgmt'], ['weather', 'Weather'], ['marine', 'Marine'], ['aviation', 'Aviation'],
  ['pubworks', 'Public works'], ['other', 'Other'],
];
const MODES = ['FM', 'DMR', 'P25', 'DSTAR', 'YSF', 'NXDN'];
const CAT_COLOR = { ham: '#e6b54f', gmrs: '#f8822b', fire: '#ff6b4a', law: '#6fa8ff', interop: '#c7a5ff', emgmt: '#5fd39a',
  weather: '#5fd39a', marine: '#2a8fb0', aviation: '#8fc9ff', pubworks: '#b0b0b0', other: '#8ea6b4', time: '#8ea6b4', reference: '#8ea6b4' };

export class FinderPanel {
  constructor(app) {
    this.app = app;
    this.data = null;
    this.cat = 'all';
    this.modes = new Set();
    this.q = '';
    this.sources = new Set(JSON.parse(localStorage.getItem('ss.finder.src') || '["rb","gmrs","rr","builtin"]'));
    this.radius = +(localStorage.getItem('ss.finder.radius') || app.config?.finder?.radius_km || 60);
    this.map = null;
    this.layer = null;
  }

  render(body) {
    const a = this.app, loc = a.location || {};
    const st = a.finderStatus || {};
    body.innerHTML = '';
    const locLine = loc.lat != null
      ? `${loc.lat.toFixed(4)}, ${loc.lon.toFixed(4)} · <b>${esc(a.grid || '')}</b> · ${esc(loc.source || 'manual')}${loc.label ? ' · ' + esc(loc.label) : ''}`
      : 'No location set yet. Enter it below, tap the map, or enable a USB GPS in Settings.';
    body.append(
      h('div', { class: 'note', html: `<b>Station location:</b> ${locLine}` }),
      h('div', { class: 'grid2' },
        h('label', { class: 'field' }, 'Latitude, longitude or grid square',
          h('input', { type: 'text', id: 'locInput', placeholder: '39.0458, -76.6413  or  FM19', value: loc.lat != null ? `${loc.lat.toFixed(5)}, ${loc.lon.toFixed(5)}` : '' })),
        h('div', { class: 'field' }, 'Set location',
          h('div', { style: { display: 'flex', gap: '6px' } },
            h('button', { class: 'btn small', onclick: () => this.saveLoc() }, 'Save'),
            window.isSecureContext && navigator.geolocation ? h('button', { class: 'btn small', onclick: () => this.deviceLoc() }, 'This device') : null,
            h('button', { class: 'btn small', onclick: () => toast('Tap the map to set your location') }, 'Tap map')))),
      h('div', { class: 'row' }, h('label', {}, 'Radius'),
        h('input', { type: 'range', min: 10, max: 250, step: 5, value: this.radius, oninput: e => { this.radius = +e.target.value; $('#radVal').textContent = this.radius + ' km'; }, onchange: () => { localStorage.setItem('ss.finder.radius', this.radius); this.search(); } }),
        h('span', { class: 'val', id: 'radVal' }, this.radius + ' km')),
      h('div', { class: 'filters' }, ...[['rb', 'Ham repeaters', st.repeaterbook], ['gmrs', 'GMRS repeaters', st.repeaterbook],
        ['rr', 'Public safety', st.radioreference], ['builtin', 'Reference channels', true]].map(([k, label, ok]) =>
        h('button', { class: 'chip' + (this.sources.has(k) ? ' on' : ''), title: ok ? '' : 'Needs API keys in Settings', onclick: e => {
          this.sources.has(k) ? this.sources.delete(k) : this.sources.add(k);
          e.target.classList.toggle('on'); localStorage.setItem('ss.finder.src', JSON.stringify([...this.sources])); this.search();
        } }, label + (ok ? '' : ' ⚠')))),
      h('div', { class: 'map', id: 'finderMap' }),
      h('div', { class: 'filters', id: 'catChips' }, ...CATS.map(([k, label]) =>
        h('button', { class: 'chip small' + (this.cat === k ? ' on' : ''), onclick: e => { this.cat = k; [...e.target.parentElement.children].forEach(b => b.classList.remove('on')); e.target.classList.add('on'); this.renderList(); } }, label))),
      h('div', { class: 'filters' }, ...MODES.map(m =>
        h('button', { class: 'chip small' + (this.modes.has(m) ? ' on' : ''), onclick: e => { this.modes.has(m) ? this.modes.delete(m) : this.modes.add(m); e.target.classList.toggle('on'); this.renderList(); } }, m)),
        h('input', { type: 'text', placeholder: 'Search name, callsign, city…', style: { flex: 1, minWidth: '140px' }, value: this.q, oninput: e => { this.q = e.target.value.toLowerCase(); this.renderList(); } })),
      h('div', { id: 'finderNotes' }),
      h('div', { class: 'row tight' },
        h('button', { class: 'btn small', onclick: () => this.search(true) }, 'Refresh'),
        h('button', { class: 'btn small', onclick: () => this.scanAll() }, 'Scan these'),
        h('button', { class: 'btn small', onclick: () => this.saveAll() }, 'Save to memories'),
        h('span', { class: 'hint', id: 'finderCount' })),
      h('div', { class: 'list', id: 'finderList' }, h('div', { class: 'empty' }, 'Searching…')),
      h('div', { id: 'finderSystems' }),
      h('p', { class: 'hint', id: 'finderAttr' }),
    );
    requestAnimationFrame(() => this.initMap());
    if (this.data) this.renderList(); else this.search();
  }

  async saveLoc(lat, lon, source = 'manual') {
    try {
      let body;
      if (lat != null) body = { lat, lon, source };
      else {
        const v = $('#locInput').value.trim();
        const m = v.match(/^(-?\d+(?:\.\d+)?)[,\s]+(-?\d+(?:\.\d+)?)$/);
        body = m ? { lat: +m[1], lon: +m[2], source } : { grid: v, source: 'grid' };
      }
      const r = await api('/api/location', { json: body });
      this.app.setLocation(r, r.grid);
      toast(`Location set · ${r.grid}`);
      this.data = null;
      this.render($('#drawerBody'));
    } catch (e) { toast('Could not set location: ' + e.message, true); }
  }
  deviceLoc() {
    navigator.geolocation.getCurrentPosition(p => this.saveLoc(p.coords.latitude, p.coords.longitude, 'browser'),
      e => toast('Location unavailable: ' + e.message, true), { enableHighAccuracy: true, timeout: 10000 });
  }

  initMap() {
    const el = $('#finderMap'); if (!el || !window.L) return;
    const loc = this.app.location || {};
    const c = loc.lat != null ? [loc.lat, loc.lon] : [39.0, -76.6];
    this.map = L.map(el, { zoomControl: true, attributionControl: true }).setView(c, loc.lat != null ? 9 : 6);
    // OpenStreetMap tiles, darkened with a CSS filter to match the theme (needs internet; the list works offline)
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 18, className: 'dark-tiles',
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    }).addTo(this.map);
    this.layer = L.layerGroup().addTo(this.map);
    this.map.on('click', e => this.saveLoc(e.latlng.lat, e.latlng.lng, 'map'));
    this.drawMap();
  }
  drawMap(list) {
    if (!this.map || !this.layer) return;
    this.layer.clearLayers();
    const loc = this.app.location || {};
    if (loc.lat != null) {
      L.marker([loc.lat, loc.lon], { icon: L.divIcon({ className: '', html: '<div class="home-pin"></div>', iconSize: [22, 22] }) }).addTo(this.layer);
      L.circle([loc.lat, loc.lon], { radius: this.radius * 1000, color: '#e6b54f', weight: 1, fillOpacity: 0.04, dashArray: '4 6' }).addTo(this.layer);
    }
    for (const r of (list || []).slice(0, 400)) {
      if (r.lat == null || r.source === 'builtin') continue;
      const col = CAT_COLOR[r.category] || '#8ea6b4';
      const m = L.marker([r.lat, r.lon], { icon: L.divIcon({ className: '', html: `<div class="pin" style="background:${col}"></div>`, iconSize: [14, 14] }) });
      m.bindPopup(`<b>${esc(fmtFreq(r.freq))} MHz</b> ${esc(r.mode)}<br>${esc(r.name)}<br><span style="color:#8ea6b4">${esc(r.city || r.agency || '')}</span>`);
      m.on('click', () => this.tune(r));
      m.addTo(this.layer);
    }
  }

  async search(force) {
    const list = $('#finderList');
    if (list) list.innerHTML = '<div class="empty">Searching…</div>';
    try {
      const q = new URLSearchParams({ radius: this.radius, sources: [...this.sources].join(',') || 'builtin' });
      this.data = await api('/api/finder?' + q);
      this.renderList();
    } catch (e) {
      if (list) list.innerHTML = `<div class="note err">Search failed: ${esc(e.message)}</div>`;
    }
  }

  filtered() {
    const d = this.data; if (!d) return [];
    return d.results.filter(r => {
      if (this.cat !== 'all') {
        const c = r.category === 'reference' || r.category === 'time' ? 'other' : r.category;
        if (this.cat === 'fire' ? c !== 'fire' : c !== this.cat) return false;
      }
      if (this.modes.size) {
        const ms = (r.modes && r.modes.length ? r.modes : [r.mode]).map(x => String(x).toUpperCase().replace('NFM', 'FM').replace('D-STAR', 'DSTAR'));
        if (![...this.modes].some(m => ms.includes(m))) return false;
      }
      if (this.q) {
        const t = `${r.name} ${r.city || ''} ${r.county || ''} ${r.agency || ''} ${r.descr || ''} ${(r.tags || []).join(' ')} ${fmtFreq(r.freq)}`.toLowerCase();
        if (!t.includes(this.q)) return false;
      }
      return true;
    });
  }

  renderList() {
    const list = $('#finderList'); if (!list || !this.data) return;
    const d = this.data, items = this.filtered();
    $('#finderNotes').innerHTML = (d.notes || []).map(n => `<div class="note">${esc(n)}</div>`).join('') +
      (d.area ? `<p class="hint">Searching ${esc(d.counties.join(', '))}</p>` : '');
    $('#finderCount').textContent = `${items.length} of ${d.results.length}`;
    $('#finderAttr').innerHTML = [d.attribution ? `${esc(d.attribution)} · <a href="https://www.repeaterbook.com" target="_blank" rel="noopener">repeaterbook.com</a>` : '',
      d.results.some(r => r.source === 'radioreference') ? 'Public safety data from <a href="https://www.radioreference.com" target="_blank" rel="noopener">RadioReference.com</a>' : '',
      'Reference channels are general US allocations; confirm local use.'].filter(Boolean).join('<br>');
    list.innerHTML = '';
    if (!items.length) { list.append(h('div', { class: 'empty' }, 'Nothing matches these filters.')); }
    const frag = document.createDocumentFragment();
    for (const r of items.slice(0, 500)) frag.append(this.row(r));
    list.append(frag);
    const sys = d.systems || [];
    $('#finderSystems').innerHTML = sys.length ? `<h4>Trunked systems nearby</h4><p class="hint">Trunk following is planned; for now tune a control or voice channel directly.</p>` +
      sys.map(s => `<div class="item" style="grid-template-columns:1fr auto"><span class="nm">${esc(s.name)}</span><a href="${esc(s.url)}" target="_blank" rel="noopener">details</a><div class="meta">${esc(s.county || '')}</div></div>`).join('') : '';
    this.drawMap(items);
  }

  row(r) {
    const src = { repeaterbook: ['rb', 'RB'], radioreference: ['rr', 'RR'], builtin: ['bi', 'REF'] }[r.source] || ['bi', r.source];
    const modes = (r.modes && r.modes.length ? r.modes : [r.mode]);
    const off = r.offset ? `${r.offset > 0 ? '+' : ''}${(r.offset / 1e6).toFixed(r.offset % 1e5 ? 3 : 1)} MHz` : '';
    const el = h('div', { class: 'item' + (r.offline ? ' off' : ''), onclick: () => this.tune(r) },
      h('span', { class: 'fq' }, fmtFreq(r.freq)),
      h('span', { class: 'nm' }, r.name || r.descr || ''),
      h('span', { class: 'acts' },
        h('button', { title: 'Tune', onclick: e => { e.stopPropagation(); this.tune(r); } }, '▶'),
        h('button', { title: 'Save to memories', onclick: e => { e.stopPropagation(); this.app.saveBookmark(r); } }, '★'),
        h('button', { title: 'Add to scan list', onclick: e => { e.stopPropagation(); this.app.addToScan(r); } }, '+')),
      h('div', { class: 'meta' },
        h('span', { class: 'badge ' + src[0] }, src[1]),
        ...modes.map(m => h('span', { class: 'badge' + (/DMR|P25|DSTAR|YSF|NXDN|M17|TETRA/i.test(m) ? ' dig' : '') }, m)),
        r.category && r.category !== 'ham' ? h('span', { class: 'badge cat-' + r.category }, r.category) : null,
        r.enc ? h('span', { class: 'badge enc' }, 'ENC') : null,
        r.tone ? h('span', {}, `PL ${r.tone}`) : null,
        r.color_code ? h('span', {}, `CC ${r.color_code}`) : null,
        off ? h('span', {}, off) : null,
        r.dist_km != null ? h('span', {}, `${r.dist_km} km ${r.compass || ''}`) : null,
        h('span', {}, [r.city, r.county && r.source !== 'repeaterbook' ? r.county : '', r.agency].filter(Boolean).join(' · ')),
        r.url ? h('a', { href: r.url, target: '_blank', rel: 'noopener', onclick: e => e.stopPropagation() }, 'info') : null));
    return el;
  }

  modeFor(r) {
    const ms = (r.modes || []).map(m => String(m).toUpperCase());
    if (r.mode && r.mode !== 'NFM' && this.app.modes.includes(r.mode)) return r.mode;
    if (ms.includes('FM') || !ms.length) return r.mode && this.app.modes.includes(r.mode) ? r.mode : 'NFM';
    const map = { 'DMR': 'DMR', 'P25': 'P25', 'DSTAR': 'DSTAR', 'YSF': 'YSF', 'NXDN': 'NXDN' };
    for (const m of ms) if (map[m]) return map[m];
    return 'NFM';
  }
  tune(r) {
    const mode = this.modeFor(r);
    this.app.tune(r.freq, { mode });
    this.app.setChannelLabel(`${r.name || ''}${r.tone ? ' · PL ' + r.tone : ''}${r.city ? ' · ' + r.city : ''}`);
    toast(`${fmtFreq(r.freq)} MHz · ${mode} · ${r.name || ''}`);
    if (window.matchMedia('(max-width: 860px)').matches) this.app.closeDrawer();
  }
  scanAll() { const it = this.filtered().slice(0, 200); this.app.setScanList(it.map(r => ({ freq: r.freq, mode: this.modeFor(r), name: r.name }))); toast(`${it.length} channels in the scan list`); this.app.openPanel('scanner'); }
  async saveAll() { const it = this.filtered().slice(0, 200); await this.app.saveBookmark(it.map(r => ({ ...r, mode: this.modeFor(r) }))); }
}
