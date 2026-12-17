// Signal Search main controller
import { AudioOut } from './audio.js';
import { renderBanner, stopMonitor } from './airsea.js';
import { DATA_MODES, DataPanel, WSJT } from './datamodes.js';
import { FinderPanel } from './finder.js';
import { Knob } from './knob.js';
import { renderBookmarks, renderRecordings, renderScanner, renderSearch, renderSettings, renderShortwave, renderSignals } from './panels.js';
import { SMeter } from './smeter.js';
import { Scope } from './spectrum.js';
import { $, $$, api, clamp, esc, fmtFreq, fmtHz, h, parseFreq, throttle, toast } from './util.js';

const STEPS = [10, 100, 500, 1000, 2500, 5000, 6250, 12500, 25000, 100000];
const MODE_GROUPS = [['Analog', ['NFM', 'AM', 'USB', 'LSB', 'CW', 'WFM', 'SAM']],
  ['Digital voice', ['DMR', 'P25', 'YSF', 'NXDN', 'NXDN96', 'DSTAR', 'DIGAUTO', 'FREEDV']],
  ['Data', ['FT8', 'FT4', 'JT65', 'JT9', 'WSPR', 'JS8', 'PSK31', 'RTTY', 'APRS']]];
const MODE_LABEL = { DIGAUTO: 'Auto', NXDN: 'NXDN48', DSTAR: 'D-Star', FREEDV: 'FreeDV' };
const PRESETS = {
  AM: [3000, 4500, 6000, 8000, 10000], SAM: [3000, 4500, 6000, 8000, 10000],
  USB: [1800, 2400, 2700, 3000], LSB: [1800, 2400, 2700, 3000], CW: [100, 250, 500, 1000],
  NFM: [6250, 8500, 11000, 12500, 16000, 20000, 25000], WFM: [150000, 180000, 200000, 250000],
  PSK31: [100, 200, 300, 500], RTTY: [300, 400, 600, 1000], APRS: [12500, 16000, 20000],
};
for (const m of WSJT) PRESETS[m] = [500, 2500, 3100];
const BAND_HOME = { '160m': [1.9e6, 'LSB'], '80m': [3.85e6, 'LSB'], '60m': [5.357e6, 'USB'], '40m': [7.2e6, 'LSB'], '30m': [10.136e6, 'USB'],
  '20m': [14.25e6, 'USB'], '17m': [18.13e6, 'USB'], '15m': [21.3e6, 'USB'], '12m': [24.95e6, 'USB'], '10m': [28.4e6, 'USB'], '6m': [50.125e6, 'USB'],
  '2m': [146.52e6, 'NFM'], '1.25m': [223.5e6, 'NFM'], '70cm': [446e6, 'NFM'], 'Air': [121.5e6, 'AM'], 'Marine': [156.8e6, 'NFM'],
  'WX': [162.55e6, 'NFM'], 'GMRS': [462.5625e6, 'NFM'], 'FM BC': [98.1e6, 'WFM'], 'CB': [27.185e6, 'AM'], 'VHF PS': [155.7525e6, 'NFM'],
  'UHF PS': [453.2125e6, 'NFM'], '800': [851.0125e6, 'P25'], 'AM BC': [1.0e6, 'AM'], 'SW 31m': [9.6e6, 'AM'], 'SW 49m': [6.0e6, 'AM'] };
Object.assign(BAND_HOME, { 'SW 41m': [7.35e6, 'AM'], 'SW 25m': [11.8e6, 'AM'], 'SW 19m': [15.4e6, 'AM'], 'WWV': [10e6, 'AM'], 'SW 60m': [4.9e6, 'AM'], 'SW 22m': [13.7e6, 'AM'], 'SW 16m': [17.7e6, 'AM'] });
const QUICK_BANDS = ['160m', '80m', '60m', '40m', '30m', '20m', '17m', '15m', '12m', '10m', '6m', 'WWV', 'AM BC', 'SW 49m', 'SW 41m', 'SW 31m', 'SW 25m', 'SW 19m', 'CB',
  'FM BC', 'Air', '2m', 'Marine', 'WX', 'VHF PS', '70cm', 'UHF PS', 'GMRS', '800'];

class App {
  constructor() {
    this.cid = localStorage.getItem('ss.cid') || (crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2));
    localStorage.setItem('ss.cid', this.cid);
    this.vfos = []; this.activeId = null; this.listening = new Set();
    this.modes = []; this.signals = []; this.activity = []; this.bookmarks = []; this.bandplan = [];
    this.step = +(localStorage.getItem('ss.step') || 12500);
    this.fps = +(localStorage.getItem('ss.fps') || 20);
    this.scanList = JSON.parse(localStorage.getItem('ss.scanList') || '[]');
    this.scanOpts = { dwell: 0.15, hold: 3 };
    this.scanState = {};
    this.autoSsb = localStorage.getItem('ss.autossb') !== '0';
    this.sweep = null;
    this.chanLabel = ''; this.chanLabelFreq = 0;
    this.meters = {};
    this.audio = new AudioOut();
    this.finder = new FinderPanel(this);
    this.data = new DataPanel(this);
    this.$cursor = $('#cursorText'); this.$spanLabel = $('#spanLabel');
    this.scope = new Scope(this, { spec: $('#spec'), wf: $('#wf'), overlay: $('#overlay'), stack: $('#scopeStack') });
    this.smeter = new SMeter($('#smeter'));
    this.sendVfoLive = throttle((id, patch) => this.send({ t: 'vfo.set', id, ...patch }), 60);
    this.buildStatic();
    this.connect();
    api('/api/bandplan').then(b => { this.bandplan = b; this.scope.bandplan = b; this.scope.dirty = true; }).catch(() => { });
    api('/api/bookmarks').then(b => { this.bookmarks = b; this.refreshMarkers(); }).catch(() => { });
    if ('serviceWorker' in navigator && window.isSecureContext) navigator.serviceWorker.register('/sw.js').catch(() => { });
  }

  // ------------------------------------------------------------ connection
  connect() {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(`${proto}//${location.host}/ws`);
    ws.binaryType = 'arraybuffer';
    this.ws = ws;
    ws.onopen = () => { ws.send(JSON.stringify({ t: 'hello', cid: this.cid })); $('#splashNote').textContent = 'Connected.'; };
    ws.onclose = () => { $('#devChip').classList.add('err'); $('#devLabel').textContent = 'Disconnected · retrying…'; setTimeout(() => this.connect(), 2000); };
    ws.onmessage = ev => {
      if (typeof ev.data !== 'string') return this.onBinary(ev.data);
      const m = JSON.parse(ev.data);
      const fn = this['on_' + m.t.replace('.', '_')];
      if (fn) fn.call(this, m);
    };
  }
  send(m) { if (this.ws && this.ws.readyState === 1) this.ws.send(JSON.stringify(m)); }
  onBinary(buf) {
    const dv = new DataView(buf);
    const type = dv.getUint8(0);
    if (type === 1) {
      const n = dv.getUint16(2, true), a = dv.getFloat64(4, true), b = dv.getFloat64(12, true), center = dv.getFloat64(20, true);
      if (Math.abs(center - this.scope.center) > 1) return;   // stale frame from before a retune
      this.scope.onFrame(a, b, new Uint8Array(buf, 32, n));
    } else if (type === 2) {
      const vid = dv.getUint16(2, true), rate = dv.getUint32(4, true);
      const pcm = new Int16Array(buf.slice(8));
      this.audio.play(vid, rate, pcm);
    }
  }

  // ------------------------------------------------------------ server messages
  on_init(m) {
    this.version = m.version; this.modes = m.modes; this.config = m.config;
    this.decoders = m.decoders; this.finderStatus = m.finder;
    this.setLocation(m.location, m.grid);
    this.on_source({ source: m.source });
    this.scope.setSpan(m.center, m.rate);
    this.vfos = m.vfos;
    const mine = this.vfos.filter(v => v.owner === this.cid);
    if (!this.activeId || !this.vfos.find(v => v.id === this.activeId)) this.activeId = (mine[0] || this.vfos[0] || {}).id;
    mine.forEach(v => this.listening.add(v.id));
    this.data.monitor = m.monitor || { active: null }; renderBanner(this.data);
    this.renderAll();
    $('#splashNote').textContent = `Connected · ${m.source.label || ''}`;
  }
  on_source(m) {
    this.source = m.source;
    const s = m.source;
    $('#devChip').classList.toggle('err', !!s.error);
    $('#devLabel').textContent = s.error ? `⚠ ${s.error}` : `${s.label || s.kind} · ${(s.rate / 1e6).toFixed(3)} MSPS`;
    this.iqrec = s.iq_recording;
    if (s.center) this.scope.setSpan(s.center, s.rate);
    this.renderDevice();
  }
  on_center(m) { this.scope.setSpan(m.center, m.rate); this.refreshMarkers(); }
  on_vfos(m) {
    this.vfos = m.vfos;
    if (!this.vfos.find(v => v.id === this.activeId)) this.activeId = (this.vfos.find(v => v.owner === this.cid) || this.vfos[0] || {}).id;
    this.renderAll();
  }
  on_vfo(m) {
    const i = this.vfos.findIndex(v => v.id === m.vfo.id);
    if (i >= 0) this.vfos[i] = m.vfo; else this.vfos.push(m.vfo);
    if (m.vfo.id === this.activeId && !this._dragging) this.renderActive();
    this.renderTabs(); this.scope.updateMarks();
  }
  on_vfo_created(m) { this.listening.add(m.id); this.selectVfo(m.id); }
  on_meters(m) {
    for (const x of m.m) this.meters[x.id] = x;
    if (m.signals) { this.signals = m.signals; this.activity = m.activity; this.refreshSignals?.(); this.iqrec = m.iqrec; }
    const v = this.active(), x = v && this.meters[v.id];
    if (x) {
      const snr = x.level - x.noise;
      const s = snr <= 48 ? `S${Math.max(1, Math.min(9, 1 + Math.floor(snr / 6)))}` : `S9+${Math.round(snr - 48)}`;
      this.smeter.set(x.sq ? snr : Math.min(snr, 3), `${s}  ${x.level.toFixed(1)} dBFS  SNR ${snr.toFixed(0)}`);
      $('#sqBadge').classList.toggle('open', x.sq && !x.oob);
      $('#sqBadge').textContent = x.oob ? 'OUT OF SPAN' : x.sq ? 'OPEN' : 'SQL';
      const tb = $('#toneBadge'); tb.hidden = !x.ctcss; if (x.ctcss) tb.textContent = `PL ${x.ctcss}`;
      $('#recBadge').hidden = !x.rec;
      $('#levelText').textContent = `${x.level.toFixed(1)} dBFS · floor ${x.noise.toFixed(1)}`;
      if (x.dec) this.renderDigital(x.dec, x.dec_running);
    }
    for (const t of $$('.vfo-tab')) {
      const mm = this.meters[t.dataset.id]; if (!mm) continue;
      t.querySelector('.lvl i').style.width = `${clamp((mm.level - mm.noise) * 2, 0, 100)}%`;
    }
    $('#devState').textContent = `DSP ${(m.load * 100).toFixed(0)}%${m.drops ? ` · ${m.drops} drops` : ''}`;
  }
  on_decoder(m) {
    if (m.vfo !== this.activeId) return;
    const log = $('#digiLog');
    log.textContent = (log.textContent + '\n' + m.line).split('\n').slice(-60).join('\n');
    log.scrollTop = log.scrollHeight;
    this.renderDigital(m.info, true);
  }
  on_aprs(m) {
    this.data.onAprs(m);
    if (m.vfo === this.activeId) this.logLine(`${m.pkt.src}: ${m.pkt.type}${m.pkt.text ? ' ' + m.pkt.text : m.pkt.comment ? ' ' + m.pkt.comment : ''}`);
  }
  on_wsjt(m) {
    this.data.onWsjt(m);
    if (m.vfo === this.activeId) { for (const d of m.decodes.slice(-20)) this.logLine(`${d.snr > 0 ? '+' : ''}${d.snr} ${String(d.df).padStart(4)} ${d.msg}`); this.renderDigital(m.info, true); }
  }
  on_text(m) {
    this.data.onText(m);
    if (m.vfo !== this.activeId) return;
    const log = $('#digiLog');
    log.textContent = (log.textContent + m.text).slice(-3000);
    log.scrollTop = log.scrollHeight;
    this.renderDigital(m.info, true);
  }
  logLine(t) {
    const log = $('#digiLog');
    log.textContent = (log.textContent + '\n' + t).split('\n').slice(-60).join('\n');
    log.scrollTop = log.scrollHeight;
  }
  on_aircraft(m) { this.data.onAircraft(m); }
  on_airmsg(m) { this.data.onAirMsg(m.msg); }
  on_ship(m) { this.data.onShip(m); }
  on_satmsg(m) { this.data.onSatMsg(m.msg); }
  on_iridium(m) { this.data.onIridium(m); }
  on_monitor(m) { this.data.onMonitor(m.monitor); }
  on_sweep(m) {
    if (m.state === 'done') { this.sweep = m.result; this.sweepProgress = null; toast(`Sweep done · ${m.result.signals.length} signals`); }
    else if (m.state === 'progress') this.sweepProgress = m;
    else { this.sweepProgress = null; if (m.text) toast(m.text, m.state === 'error'); }
    if (this.panel === 'search') this.refreshSearch?.(m.state);
  }
  on_event(m) { toast(m.text, m.level === 'error'); }
  on_location(m) { this.setLocation(m.location, m.grid); }
  on_config(m) { this.config = m.config; this.finderStatus = m.finder; }
  on_bookmarks(m) { this.bookmarks = m.bookmarks; this.refreshMarkers(); }
  on_scan(m) {
    this.scanState[m.id] = m.state === 'stopped' ? null : m;
    if (m.state === 'hold' && m.item) this.setChannelLabel(`Scan hold · ${m.item.name || ''}`);
    if (this.panel === 'scanner') renderScanner(this, $('#drawerBody'));
    if (this.panel === 'search') this.refreshSearch?.('scan');
  }

  // ------------------------------------------------------------ helpers
  active() { return this.vfos.find(v => v.id === this.activeId); }
  isMine(v) { return v.owner === this.cid; }
  setLocation(loc, grid) { this.location = loc || {}; this.grid = grid || ''; }
  snap(f) { return Math.round(f / this.step) * this.step; }
  snapToSignal(f) {
    const pxHz = (this.scope.ve - this.scope.vs) / this.scope.spec.clientWidth;
    let best = null;
    for (const s of this.signals) {
      const d = Math.abs(s.freq - f);
      if (d <= Math.max(s.bw / 2, 6 * pxHz) && (!best || d < Math.abs(best.freq - f))) best = s;
    }
    if (!best) return this.snap(f);
    const c = this.snap(best.freq);
    return Math.abs(c - best.freq) <= Math.min(1500, this.step / 3) ? c : Math.round(best.freq / 100) * 100;
  }
  labelFor(f, tol = 2500) {
    const pools = [this.bookmarks, this.finder.data ? this.finder.data.results : []];
    for (const p of pools) for (const x of p || []) if (Math.abs(x.freq - f) <= tol) return x.name || '';
    return '';
  }
  bandFor(f) { return this.bandplan.filter(b => f >= b.lo && f <= b.hi).map(b => b.name).join(' · '); }

  // ------------------------------------------------------------ actions
  selectVfo(id) {
    this.activeId = id;
    if (!this.listening.has(id)) { this.listening.add(id); this.send({ t: 'listen', id, on: true }); }
    this.renderAll();
  }
  tune(f, opts = {}) {
    const v = this.active(); if (!v) return;
    f = Math.round(f);
    v.freq = f;
    const patch = { freq: f };
    if (opts.mode && opts.mode !== v.mode && this.modes.includes(opts.mode)) { patch.mode = opts.mode; }
    else if (!opts.mode && this.autoSsb && (v.mode === 'USB' || v.mode === 'LSB') && f < 30e6) {
      const want = (f < 10e6 && !(f >= 5.3e6 && f <= 5.41e6)) ? 'LSB' : 'USB';
      if (want !== v.mode) patch.mode = want;
    }
    if (opts.live) this.sendVfoLive(v.id, patch); else this.send({ t: 'vfo.set', id: v.id, ...patch });
    if (Math.abs(f - this.chanLabelFreq) > 2000) this.setChannelLabel(this.labelFor(f));
    // keep the tuned frequency in view
    const s = this.scope, w = s.ve - s.vs;
    if ((f < s.vs + w * 0.03 || f > s.ve - w * 0.03) && Math.abs(f - s.center) < s.rate / 2) s.setView(f - w / 2, f + w / 2);
    this.renderFreq(); this.scope.updateMarks(); this.renderInfo();
  }
  stepTune(dir) { const v = this.active(); if (v) this.tune(this.snap(v.freq) + dir * this.step, { live: true }); }
  seek(dir) {
    // jump to the nearest detected signal above/below the current frequency
    const v = this.active(); if (!v) return;
    const gap = Math.max(this.step, (v.hi - v.lo) / 2);
    const c = this.signals.filter(s => dir > 0 ? s.freq > v.freq + gap : s.freq < v.freq - gap)
      .sort((a, b) => dir > 0 ? a.freq - b.freq : b.freq - a.freq);
    if (c.length) { this.tune(this.snapToSignal(c[0].freq)); return; }
    // nothing in view: move a screen-width along the band so new signals come into view
    const w = this.scope.ve - this.scope.vs;
    this.tune(this.snap(v.freq + dir * w * 0.8));
    toast(dir > 0 ? 'No signal above · moved up the band' : 'No signal below · moved down the band');
  }
  setMode(mode) {
    const v = this.active(); if (!v) return;
    this.send({ t: 'vfo.set', id: v.id, mode });
  }
  setFilter(lo, hi) {
    const v = this.active(); if (!v) return;
    v.lo = lo; v.hi = hi;
    this.sendVfoLive(v.id, { lo, hi });
    this.renderFilter(); this.scope.updateMarks();
  }
  vset(patch) { const v = this.active(); if (!v) return; Object.assign(v, patch); this.send({ t: 'vfo.set', id: v.id, ...patch }); this.renderActive(); }
  setChannelLabel(t) { this.chanLabel = t || ''; this.chanLabelFreq = this.active()?.freq || 0; $('#chanText').textContent = this.chanLabel; }
  async saveBookmark(r) {
    const items = (Array.isArray(r) ? r : [r]).map(x => ({ freq: x.freq, name: x.name || fmtFreq(x.freq), mode: x.mode || 'NFM', tone: x.tone || '',
      category: x.category || '', source: x.source || 'manual', lat: x.lat, lon: x.lon }));
    this.bookmarks = await api('/api/bookmarks', { json: items });
    this.refreshMarkers();
    toast(items.length > 1 ? `Saved ${items.length} memories` : `Saved ${items[0].name}`);
  }
  addToScan(r) { this.scanList.push({ freq: r.freq, mode: r.mode || 'NFM', name: r.name || '' }); this.setScanList(this.scanList); toast(`Added ${fmtFreq(r.freq)} to the scan list`); }
  setScanList(l) { this.scanList = l; localStorage.setItem('ss.scanList', JSON.stringify(l)); }
  async setSource(spec) {
    toast('Switching receiver…');
    try {
      const res = await fetch('/api/source', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(spec) });
      const r = await res.json().catch(() => ({ ok: false, error: `HTTP ${res.status}` }));
      if (res.status === 400) toast(r.error, true, 5000);
      else if (!r.ok) toast(`${r.error || 'Receiver failed'} (demo band running instead)`, true, 7000);
      else toast('Receiver ready');
    } catch (e) { toast(e.message, true); }
  }
  refreshMarkers() {
    const mk = this.bookmarks.map(b => ({ freq: b.freq, label: b.name, color: '#e6b54f' }));
    const res = this.finder.data ? this.finder.data.results.filter(r => r.source !== 'builtin').slice(0, 300) : [];
    for (const r of res) mk.push({ freq: r.freq, label: r.name, color: r.source === 'radioreference' ? '#ff8a6b' : '#9fe0ff' });
    this.scope.markers = mk; this.scope.dirty = true;
  }
  onViewChange() { }
  onRangeChange(floor, range) { $('#floorSlider').value = floor; $('#rangeSlider').value = range; }

  // ------------------------------------------------------------ UI build
  buildStatic() {
    // splash
    $('#startBtn').onclick = () => { this.audio.start(); $('#splash').classList.add('gone'); setTimeout(() => $('#splash').remove(), 600); };
    $('#audioBtn').onclick = () => {
      if (!this.audio.ctx || !this.audio.running) { this.audio.start(); $('#audioBtn').classList.remove('muted'); return; }
      this.audio.setMuted(!this.audio.muted); $('#audioBtn').classList.toggle('muted', this.audio.muted);
    };
    // steps
    const steps = $('#steps');
    for (const s of STEPS) steps.append(h('button', { 'data-v': s, onclick: () => { this.step = s; localStorage.setItem('ss.step', s); this.renderSteps(); } }, fmtHz(s).replace(' ', '')));
    this.renderSteps();
    // tuning knob + buttons (press and hold the arrows to keep tuning)
    this.knob = new Knob($('#knob'), n => this.stepTune(n));
    const hold = (id, fn) => {
      const b = $(id); let t1, t2;
      const stop = () => { clearTimeout(t1); clearInterval(t2); b.classList.remove('held'); };
      b.addEventListener('pointerdown', e => { e.preventDefault(); fn(); b.classList.add('held'); t1 = setTimeout(() => { t2 = setInterval(fn, 90); }, 420); });
      for (const ev of ['pointerup', 'pointerleave', 'pointercancel']) b.addEventListener(ev, stop);
    };
    hold('#stepUp', () => this.stepTune(1)); hold('#stepDn', () => this.stepTune(-1));
    hold('#stepUp10', () => this.stepTune(10)); hold('#stepDn10', () => this.stepTune(-10));
    $('#seekUp').onclick = () => this.seek(1); $('#seekDn').onclick = () => this.seek(-1);
    const bands = $('#bands');
    for (const b of QUICK_BANDS) bands.append(h('button', { onclick: () => { const [f, m] = BAND_HOME[b]; this.tune(f, { mode: m }); } }, b));
    // modes
    const mg = $('#modeGrid');
    for (const [label, ms] of MODE_GROUPS) {
      mg.append(h('div', { class: 'sep' }, label));
      for (const m of ms) mg.append(h('button', { 'data-mode': m, onclick: () => this.setMode(m) }, MODE_LABEL[m] || m));
    }
    $('#autoSsbBtn').onclick = () => { this.autoSsb = !this.autoSsb; localStorage.setItem('ss.autossb', this.autoSsb ? '1' : '0'); $('#autoSsbBtn').classList.toggle('on', this.autoSsb); };
    $('#autoSsbBtn').classList.toggle('on', this.autoSsb);
    $('#freedvMode').onchange = e => this.vset({ freedv_mode: e.target.value });
    // filter sliders
    for (const [id, key] of [['#loSlider', 'lo'], ['#hiSlider', 'hi']]) {
      $(id).oninput = e => { const v = this.active(); if (!v) return; const val = +e.target.value; key === 'lo' ? this.setFilter(Math.min(val, v.hi - 50), v.hi) : this.setFilter(v.lo, Math.max(val, v.lo + 50)); };
    }
    // agc
    for (const b of $$('#agcSeg button')) b.onclick = () => this.vset({ agc: b.dataset.v });
    $('#sqSlider').oninput = e => this.vset({ squelch: +e.target.value, squelch_auto: false });
    $('#sqAuto').onclick = () => { const v = this.active(); this.vset({ squelch_auto: !v.squelch_auto }); };
    $('#nrBtn').onclick = () => this.vset({ nr: !this.active().nr });
    $('#anBtn').onclick = () => this.vset({ autonotch: !this.active().autonotch });
    $('#ctBtn').onclick = () => this.vset({ ctcss_filter: !this.active().ctcss_filter });
    $('#deBtn').onclick = () => this.vset({ deemph: !this.active().deemph });
    $('#nrSlider').oninput = e => this.vset({ nr_strength: +e.target.value });
    $('#notchSlider').onchange = e => this.vset({ notch_hz: +e.target.value });
    $('#notchSlider').oninput = e => { $('#notchVal').textContent = +e.target.value ? `${e.target.value} Hz` : 'off'; };
    $('#nbBtn').onclick = () => { const nb = this.source?.nb || {}; this.send({ t: 'device', nb: { enabled: !nb.enabled } }); };
    $('#nbSlider').onchange = e => this.send({ t: 'device', nb: { threshold: +e.target.value } });
    $('#volSlider').oninput = e => this.vset({ volume: +e.target.value });
    $('#muteBtn').onclick = () => this.vset({ muted: !this.active().muted });
    $('#recBtn').onclick = () => { const v = this.active(); const on = !(this.meters[v.id]?.rec); this.send({ t: 'rec', id: v.id, on }); toast(on ? 'Recording audio' : 'Recording saved'); };
    $('#screenRecBtn').onclick = () => this.toggleScreenRec();
    // scope bar
    for (const b of $$('#viewSeg button')) b.onclick = () => { this.scope.setMode(b.dataset.v); this.renderScopeBar(); };
    $('#palette').value = this.scope.paletteName;
    $('#palette').onchange = e => this.scope.setPalette(e.target.value);
    $('#zoomIn').onclick = () => this.scope.zoom(0.5, this.active()?.freq);
    $('#zoomOut').onclick = () => this.scope.zoom(2, this.active()?.freq);
    $('#zoomFit').onclick = () => this.scope.setView(this.scope.center - this.scope.rate / 2, this.scope.center + this.scope.rate / 2);
    $('#peakBtn').onclick = () => { this.scope.showPeak = !this.scope.showPeak; this.scope.peak = null; this.renderScopeBar(); };
    $('#avgBtn').onclick = () => { this.scope.showAvg = !this.scope.showAvg; this.scope.avg = null; this.renderScopeBar(); };
    $('#sigBtn').onclick = () => { this.scope.showSignals = !this.scope.showSignals; this.renderScopeBar(); };
    $('#autoRangeBtn').onclick = () => { this.scope.autoRange = !this.scope.autoRange; this.renderScopeBar(); };
    $('#floorSlider').oninput = e => { this.scope.autoRange = false; this.scope.floor = +e.target.value; this.scope.dirty = true; this.renderScopeBar(); };
    $('#rangeSlider').oninput = e => { this.scope.autoRange = false; this.scope.range = +e.target.value; this.scope.dirty = true; this.renderScopeBar(); };
    this.scope.setMode(this.scope.mode); this.renderScopeBar();
    // frequency display interactions
    this.bindFreq();
    // panels
    for (const b of $$('[data-panel]')) b.onclick = () => this.openPanel(b.dataset.panel);
    $('#drawerClose').onclick = () => this.closeDrawer();
    $('#monStop').onclick = () => stopMonitor(this.data);
    $('#monOpen').onclick = () => { const a = this.data.monitor?.active; this.data.tab = a === 'AIS' ? 'sea' : ['STDC', 'AERO', 'IRIDIUM'].includes(a) ? 'sat' : 'air'; this.openPanel('data'); };
    for (const b of $$('.mobilebar [data-m]')) b.onclick = () => {
      if (b.dataset.m === 'controls') { $('#side').classList.toggle('open'); this.closeDrawer(); }
      else this.openPanel('more');
    };
    // keyboard
    document.addEventListener('keydown', e => {
      if (e.target.matches('input, select, textarea')) return;
      if (e.key === 'ArrowRight') { this.stepTune(1); e.preventDefault(); }
      else if (e.key === 'ArrowLeft') { this.stepTune(-1); e.preventDefault(); }
      else if (e.key === 'ArrowUp') { this.stepTune(10); e.preventDefault(); }
      else if (e.key === 'ArrowDown') { this.stepTune(-10); e.preventDefault(); }
      else if (e.key === '+' || e.key === '=') this.scope.zoom(0.5, this.active()?.freq);
      else if (e.key === '-') this.scope.zoom(2, this.active()?.freq);
      else if (/^[0-9.]$/.test(e.key) && !e.ctrlKey && !e.metaKey) { this.freqEntry(e.key); e.preventDefault(); }
      else if (e.key === 'Escape') this.closeDrawer();
    });
  }

  bindFreq() {
    const el = $('#freq');
    let swipe = null, press = null;
    el.addEventListener('wheel', e => {
      e.preventDefault();
      const d = e.target.closest('.d'); const p = d ? +d.dataset.p : Math.log10(this.step);
      const v = this.active(); if (!v) return;
      this.tune(v.freq + (e.deltaY < 0 ? 1 : -1) * Math.pow(10, p), { live: true });
    }, { passive: false });
    el.addEventListener('pointerdown', e => {
      const d = e.target.closest('.d'); if (!d) return;
      swipe = { y: e.clientY, p: +d.dataset.p, acc: 0, moved: false, half: e.offsetY < d.offsetHeight / 2 ? 1 : -1 };
      el.setPointerCapture(e.pointerId);
      press = setTimeout(() => { if (swipe && !swipe.moved) { swipe = null; this.freqEntry(''); } }, 550);
    });
    el.addEventListener('pointermove', e => {
      if (!swipe) return;
      const dy = swipe.y - e.clientY;
      if (Math.abs(dy) > 14) {
        swipe.moved = true; clearTimeout(press);
        const n = Math.trunc(dy / 14); swipe.y -= n * 14;
        const v = this.active(); if (v) this.tune(v.freq + n * Math.pow(10, swipe.p), { live: true });
      }
    });
    el.addEventListener('pointerup', () => {
      clearTimeout(press);
      if (swipe && !swipe.moved) { const v = this.active(); if (v) this.tune(v.freq + swipe.half * Math.pow(10, swipe.p)); }
      swipe = null;
    });
    el.addEventListener('dblclick', () => this.freqEntry(''));
    const inp = $('#freqInput');
    inp.addEventListener('keydown', e => {
      if (e.key === 'Enter') { const f = parseFreq(inp.value); inp.hidden = true; if (f) this.tune(f); else toast('Could not read that frequency', true); }
      if (e.key === 'Escape') inp.hidden = true;
    });
    inp.addEventListener('blur', () => { inp.hidden = true; });
  }
  freqEntry(first) { const inp = $('#freqInput'); inp.hidden = false; inp.value = first; inp.focus(); }

  openPanel(name) {
    const titles = { search: 'Band search', finder: 'Frequency Finder', signals: 'Signals', bookmarks: 'Memories', scanner: 'Scanner', shortwave: 'Shortwave schedule',
      recordings: 'Recordings', settings: 'Settings', more: 'More', data: 'Data · Air · Sea' };
    if (this.panel === name && $('#drawer').classList.contains('open')) return this.closeDrawer();
    this.panel = name;
    $('#side').classList.remove('open');
    const d = $('#drawer'), body = $('#drawerBody');
    d.classList.toggle('wide', name === 'finder' || name === 'data');
    $('#drawerTitle').textContent = titles[name] || name;
    d.classList.add('open');
    for (const b of $$('[data-panel]')) b.classList.toggle('on', b.dataset.panel === name);
    this.refreshSignals = null; this.refreshSearch = null;
    if (name === 'finder') this.finder.render(body);
    else if (name === 'signals') renderSignals(this, body);
    else if (name === 'search') renderSearch(this, body);
    else if (name === 'bookmarks') renderBookmarks(this, body);
    else if (name === 'scanner') renderScanner(this, body);
    else if (name === 'shortwave') renderShortwave(this, body);
    else if (name === 'recordings') renderRecordings(this, body);
    else if (name === 'settings') renderSettings(this, body);
    else if (name === 'data') this.data.render(body);
    else if (name === 'more') {
      body.innerHTML = '';
      body.append(h('div', { class: 'list' }, ...[['search', 'Band search (sweep and search scan)'], ['data', 'Data, aircraft and ships (APRS, ADS-B, AIS, FT8…)'], ['bookmarks', 'Memories'], ['shortwave', 'Shortwave schedule'], ['recordings', 'Recordings'], ['settings', 'Settings'], ['manual', 'User manual']]
        .map(([k, t]) => h('div', { class: 'item', onclick: () => k === 'manual' ? window.open('/manual/', '_blank', 'noopener') : this.openPanel(k) }, h('span', { class: 'nm' }, t), h('span'), h('span', {}, '›')))));
    }
  }
  closeDrawer() { $('#drawer').classList.remove('open'); this.panel = null; this.refreshSignals = null; for (const b of $$('[data-panel]')) b.classList.remove('on'); }

  // ------------------------------------------------------------ rendering
  renderAll() { this.renderTabs(); this.renderActive(); this.scope.updateMarks(); }
  renderSteps() { for (const b of $$('#steps button')) b.classList.toggle('on', +b.dataset.v === this.step); $('#knobStep').textContent = `${fmtHz(this.step)} / click`; }
  renderScopeBar() {
    const s = this.scope;
    for (const b of $$('#viewSeg button')) b.classList.toggle('on', b.dataset.v === s.mode);
    $('#peakBtn').classList.toggle('on', s.showPeak); $('#avgBtn').classList.toggle('on', s.showAvg);
    $('#sigBtn').classList.toggle('on', s.showSignals); $('#autoRangeBtn').classList.toggle('on', s.autoRange);
  }
  renderTabs() {
    const box = $('#vfoTabs'); box.innerHTML = '';
    for (const v of this.vfos) {
      const mine = this.isMine(v);
      const listening = this.listening.has(v.id);
      box.append(h('div', { class: 'vfo-tab' + (v.id === this.activeId ? ' active' : ''), 'data-id': v.id, onclick: () => this.selectVfo(v.id) },
        h('div', {}, h('div', { class: 'f' }, `${fmtFreq(v.freq, 4)}`), h('div', { class: 'm' }, `#${v.id} · ${v.mode}${mine ? '' : ' · other device'}${v.name ? ' · ' + v.name : ''}`)),
        h('button', { class: 'ico' + (listening ? '' : ' listen-off'), title: listening ? 'Stop listening here' : 'Listen here', onclick: e => {
          e.stopPropagation(); const on = !listening; on ? this.listening.add(v.id) : this.listening.delete(v.id); this.send({ t: 'listen', id: v.id, on }); this.renderTabs();
        } }, '🔊'),
        mine && this.vfos.filter(x => this.isMine(x)).length > 1 ? h('button', { class: 'ico', title: 'Remove receiver', onclick: e => { e.stopPropagation(); this.send({ t: 'vfo.del', id: v.id }); this.audio.drop(v.id); } }, '✕') : h('span'),
        h('div', { class: 'lvl' }, h('i'))));
    }
    box.append(h('button', { class: 'vfo-add', onclick: () => {
      const v = this.active(); const f = v ? v.freq + 25000 : this.scope.center;
      this.send({ t: 'vfo.new', freq: f, mode: v ? v.mode : 'NFM' });
    } }, '+ Add receiver'));
  }
  renderActive() {
    const v = this.active(); if (!v) return;
    $('#vfoBadge').textContent = `RX ${v.id}`;
    $('#modeBadge').textContent = MODE_LABEL[v.mode] || v.mode;
    for (const b of $$('#modeGrid button')) b.classList.toggle('on', b.dataset.mode === v.mode);
    $('#freedvRow').hidden = v.mode !== 'FREEDV';
    $('#freedvMode').value = v.freedv_mode;
    for (const b of $$('#agcSeg button')) b.classList.toggle('on', b.dataset.v === v.agc);
    $('#sqSlider').value = v.squelch; $('#sqVal').textContent = v.squelch <= -149 ? 'open' : `${v.squelch} dB`;
    $('#sqAuto').classList.toggle('on', v.squelch_auto);
    $('#sqHint').textContent = v.squelch_auto ? 'opens 8 dB above the noise floor' : '';
    $('#nrBtn').classList.toggle('on', v.nr); $('#anBtn').classList.toggle('on', v.autonotch);
    $('#ctBtn').classList.toggle('on', v.ctcss_filter); $('#deBtn').classList.toggle('on', v.deemph);
    $('#ctBtn').hidden = v.mode !== 'NFM'; $('#deBtn').hidden = v.mode !== 'WFM';
    $('#nrSlider').value = v.nr_strength; $('#nrVal').textContent = Math.round(v.nr_strength * 100) + '%';
    $('#notchSlider').value = v.notch_hz; $('#notchVal').textContent = v.notch_hz ? `${v.notch_hz} Hz` : 'off';
    $('#volSlider').value = v.volume; $('#volVal').textContent = Math.round(v.volume * 100) + '%';
    $('#muteBtn').classList.toggle('on', v.muted);
    $('#recBtn').classList.toggle('on', v.recording);
    const voice = ['DMR', 'P25', 'YSF', 'NXDN', 'NXDN96', 'DSTAR', 'DIGAUTO', 'FREEDV'].includes(v.mode);
    const data = DATA_MODES.includes(v.mode);
    $('#digiCard').hidden = !voice && !data;
    $('#digiTitle').textContent = data ? `${MODE_LABEL[v.mode] || v.mode} decoder` : 'Digital voice';
    $('#digiOpen').hidden = !data;
    if (this._digiMode !== v.mode + v.id) { this._digiMode = v.mode + v.id; $('#digiLog').textContent = ''; $('#digiInfo').innerHTML = ''; }
    const need = v.mode === 'FREEDV' ? ['freedv', 'freedv_rx', 'scripts/install-decoders.sh'] : voice ? ['dsd', 'dsd-fme', 'scripts/install-decoders.sh']
      : v.mode === 'APRS' ? ['direwolf', 'direwolf', 'sudo apt install direwolf'] : v.mode === 'WSPR' ? ['wsprd', 'wsprd', 'sudo apt install wsjtx']
        : v.mode === 'JS8' ? ['js8', 'js8', 'sudo apt install js8call'] : WSJT.includes(v.mode) ? ['jt9', 'jt9', 'sudo apt install wsjtx'] : null;
    if (need && this.decoders && !this.decoders[need[0]]) $('#digiInfo').innerHTML = `<span class="note err" style="grid-column:1/-1">${need[1]} is not installed on the receiver. Run: ${need[2]}</span>`;
    this.renderFilter(); this.renderFreq(); this.renderInfo();
  }
  renderDigital(info, running) {
    const v = this.active(); if (!v) return;
    const rows = [['Decoder', running ? 'running' : 'stopped']];
    if (info.tg) rows.push(['Talkgroup', info.tg]);
    if (info.src) rows.push(['Source ID', info.src]);
    if (info.cc) rows.push(['Color code', info.cc]);
    if (info.nac) rows.push(['NAC', info.nac]);
    if (info.ran) rows.push(['RAN', info.ran]);
    if (info.call) rows.push(['Callsign', info.call]);
    if (info.sync != null) rows.push(['Modem sync', String(info.sync) === '1' ? 'locked' : 'searching']);
    if (info.snr != null) rows.push(['SNR', `${info.snr} dB`]);
    if (info.enc) rows.push(['Encryption', 'ENC (muted)']);
    if (info.packets != null) rows.push(['Packets', info.packets]);
    if (info.last && typeof info.last === 'string') rows.push(['Last heard', info.last]);
    if (info.slots != null) rows.push(['Slots decoded', info.slots]);
    if (info.decodes != null) rows.push(['Decodes', `${info.decodes}${info.last_count != null ? ` (last slot ${info.last_count})` : ''}`]);
    if (info.last_slot) rows.push(['Last slot', `${info.last_slot} UTC`]);
    if (info.chars != null) rows.push(['Characters', info.chars]);
    if (info.afc != null) rows.push(['AFC', `${info.afc > 0 ? '+' : ''}${info.afc} Hz`]);
    $('#digiInfo').innerHTML = rows.map(([k, x]) => `<b>${esc(k)}</b><span>${esc(x)}</span>`).join('');
    if (info.tg || info.src || info.call) $('#chanText').textContent = [info.tg && `TG ${info.tg}`, info.src && `ID ${info.src}`, info.call].filter(Boolean).join(' · ');
  }
  renderFilter() {
    const v = this.active(); if (!v) return;
    const wide = v.mode === 'WFM', lim = wide ? 150000 : (['NFM', 'DMR', 'P25', 'YSF', 'NXDN', 'NXDN96', 'DSTAR', 'DIGAUTO', 'APRS'].includes(v.mode) ? 20000 : 10000);
    for (const [id, val] of [['#loSlider', v.lo], ['#hiSlider', v.hi]]) { const s = $(id); s.min = -lim; s.max = lim; s.step = wide ? 1000 : 10; s.value = val; }
    $('#loVal').textContent = fmtHz(v.lo); $('#hiVal').textContent = fmtHz(v.hi);
    $('#bwVal').textContent = fmtHz(v.hi - v.lo);
    const pre = $('#bwPresets'); pre.innerHTML = '';
    for (const w of PRESETS[v.mode] || PRESETS.NFM) {
      pre.append(h('button', { class: Math.abs((v.hi - v.lo) - w) < 1 ? 'on' : '', onclick: () => {
        if (v.mode === 'USB' || v.mode === 'FREEDV') this.setFilter(100, 100 + w);
        else if (WSJT.includes(v.mode)) this.setFilter(w > 600 ? 50 : 1250, w > 600 ? 50 + w : 1250 + w);
        else if (v.mode === 'LSB') this.setFilter(-100 - w, -100);
        else if (v.mode === 'CW') this.setFilter(700 - w / 2, 700 + w / 2);
        else this.setFilter(-w / 2, w / 2);
        this.renderFilter();
      } }, fmtHz(w).replace(' kHz', 'k').replace(' Hz', '')));
    }
  }
  renderFreq() {
    const v = this.active(); if (!v) return;
    const f = Math.max(0, Math.round(v.freq));
    const s = String(f).padStart(10, '0');           // up to 9.999 GHz
    const el = $('#freq'); el.innerHTML = '';
    let lead = true;
    for (let i = 0; i < s.length; i++) {
      const p = s.length - 1 - i;
      if (s[i] !== '0' || p <= 6) lead = false;
      el.append(h('span', { class: 'd' + (lead ? ' lead' : ''), 'data-p': p }, s[i]));
      if (p % 3 === 0 && p > 0) el.append(h('span', { class: 'sep' }, '.'));
    }
    el.append(h('span', { class: 'unit' }, 'MHz'));
    // collapse leading groups of ghost digits on narrow screens
    $$('.d.lead', el).slice(0, window.innerWidth < 860 ? 3 : 0).forEach(x => { x.nextSibling?.classList?.contains('sep') && x.nextSibling.remove(); x.remove(); });
    const t = $$('.vfo-tab.active .f')[0]; if (t) t.textContent = fmtFreq(v.freq, 4);
  }
  renderInfo() {
    const v = this.active(); if (!v) return;
    const band = this.bandFor(v.freq);
    const parts = [];
    if (band) parts.push(`<span class="tag">${esc(band)}</span>`);
    const lbl = this.labelFor(v.freq);
    if (lbl) parts.push(`<b>${esc(lbl)}</b>`);
    parts.push(`${esc(v.mode)} · ${esc(fmtHz(v.hi - v.lo))} filter · step ${esc(fmtHz(this.step))}`);
    if (Math.abs(v.freq - this.scope.center) > this.scope.rate / 2) parts.push('<span style="color:#ef5b45">outside the captured span</span>');
    $('#infoText').innerHTML = parts.join(' &nbsp;·&nbsp; ');
  }
  renderDevice() {
    const s = this.source; if (!s) return;
    const box = $('#devControls'); box.innerHTML = '';
    box.append(h('div', { class: 'toggles' },
      s.gains && s.gains.length ? h('button', { class: 'chip' + (s.agc ? ' on' : ''), onclick: () => this.send({ t: 'device', agc: !s.agc }) }, 'Hardware AGC') : null,
      h('button', { class: 'chip' + (s.dc_remove ? ' on' : ''), onclick: () => this.send({ t: 'device', dc_remove: !s.dc_remove }) }, 'DC removal'),
      h('button', { class: 'chip rec' + (s.iq_recording ? ' on' : ''), onclick: () => this.send({ t: 'iqrec', on: !s.iq_recording }) }, s.iq_recording ? '■ IQ rec' : '● IQ rec')));
    for (const g of s.gains || []) {
      const val = h('span', { class: 'val' }, `${(+g.value).toFixed(1)} dB`);
      box.append(h('div', { class: 'row devgain' }, h('label', {}, g.name),
        h('input', { type: 'range', min: g.min, max: g.max, step: g.step || 1, value: g.value,
          oninput: e => { val.textContent = `${(+e.target.value).toFixed(1)} dB`; },
          onchange: e => this.send({ t: 'device', gains: { [g.name]: +e.target.value } }) }), val));
    }
    box.append(h('div', { class: 'row' }, h('label', {}, 'PPM'), h('input', { type: 'number', step: 0.1, value: s.ppm || 0, style: { width: '80px' },
      onchange: e => this.send({ t: 'device', ppm: +e.target.value }) })));
    for (const st of s.settings || []) {
      let ctl;
      if (st.type === 0 || /^(true|false)$/i.test(st.value)) {
        const on = String(st.value).toLowerCase() === 'true';
        ctl = h('button', { class: 'chip' + (on ? ' on' : ''), onclick: () => this.send({ t: 'device', settings: { [st.key]: !on } }) }, on ? 'on' : 'off');
      } else if (st.options && st.options.length) {
        ctl = h('select', { onchange: e => this.send({ t: 'device', settings: { [st.key]: e.target.value } }) }, ...st.options.map(o => h('option', { selected: o === st.value }, o)));
      } else ctl = h('input', { type: 'text', value: st.value || '', onchange: e => this.send({ t: 'device', settings: { [st.key]: e.target.value } }) });
      box.append(h('div', { class: 'row', title: st.description || '' }, h('label', {}, st.name || st.key), ctl));
    }
    const nb = s.nb || {};
    $('#nbBtn').classList.toggle('on', !!nb.enabled);
    $('#nbSlider').value = nb.threshold || 8; $('#nbVal').textContent = `${nb.threshold || 8}×`;
  }

  // ------------------------------------------------------------ screen recording (waterfall + audio -> .webm)
  toggleScreenRec() {
    if (this.rec) { this.rec.stop(); return; }
    if (!window.MediaRecorder) return toast('This browser cannot record the screen', true);
    const W = 1280, H = 720, c = document.createElement('canvas'); c.width = W; c.height = H;
    const g = c.getContext('2d');
    const badge = new Image(); badge.src = '/static/img/badge-180.png';
    let run = true;
    const draw = () => {
      if (!run) return;
      g.fillStyle = '#030b10'; g.fillRect(0, 0, W, H);
      g.drawImage(this.scope.spec, 0, 70, W, 260); g.drawImage(this.scope.wf, 0, 330, W, 390);
      g.drawImage(badge, 10, 6, 80, 62);
      const v = this.active();
      g.fillStyle = '#fef5d9'; g.font = '700 34px DSEG7, monospace'; g.fillText(v ? fmtFreq(v.freq, 4) : '', 110, 50);
      g.fillStyle = '#e6b54f'; g.font = '800 italic 18px Exo2, sans-serif'; g.fillText(`${v ? v.mode : ''} · SIGNAL SEARCH · ${new Date().toISOString().slice(0, 19).replace('T', ' ')}Z`, 420, 46);
      requestAnimationFrame(draw);
    };
    draw();
    const stream = c.captureStream(25);
    if (this.audio.recDest) for (const t of this.audio.recDest.stream.getAudioTracks()) stream.addTrack(t);
    const chunks = [];
    const mr = new MediaRecorder(stream, { mimeType: MediaRecorder.isTypeSupported('video/webm;codecs=vp9,opus') ? 'video/webm;codecs=vp9,opus' : 'video/webm' });
    mr.ondataavailable = e => e.data.size && chunks.push(e.data);
    mr.onstop = () => {
      run = false; this.rec = null; $('#screenRecBtn').classList.remove('on');
      const a = h('a', { href: URL.createObjectURL(new Blob(chunks, { type: 'video/webm' })), download: `signal-search-${Date.now()}.webm` });
      document.body.append(a); a.click(); a.remove(); toast('Screen recording saved');
    };
    mr.start(1000); this.rec = mr; $('#screenRecBtn').classList.add('on'); toast('Recording the screen and audio');
  }
}

window.app = new App();
