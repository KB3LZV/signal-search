// Spectrum (2D / 3D terrain) + waterfall + all the tuning interactions.
import { clamp, fmtHz, throttle } from './util.js';

const PALETTES = {
  warden: ['#02080c', '#05192a', '#0a3550', '#0f5f7a', '#2a8fb0', '#7fb9a8', '#e6b54f', '#f8ad2b', '#fef5d9', '#ffffff'],
  sunset: ['#04030c', '#1e0a32', '#4a0f4a', '#a3214a', '#e2463a', '#f8822b', '#f8ad2b', '#ffe9a8', '#ffffff'],
  classic: ['#000000', '#000060', '#0000d0', '#0080ff', '#00e0ff', '#40ff80', '#ffff00', '#ff8000', '#ff0000', '#ffffff'],
  night: ['#000000', '#1a0000', '#4a0000', '#900000', '#d01a10', '#ff5a3c', '#ffb090', '#ffe8d8'],
  mono: ['#000000', '#202020', '#606060', '#a0a0a0', '#e0e0e0', '#ffffff'],
};
const BAND_COLORS = { ham: '#e6b54f', public: '#ef5b45', marine: '#2a8fb0', aviation: '#8fc9ff', broadcast: '#b48cff',
  weather: '#5fd39a', gmrs: '#f8822b', cb: '#8ea6b4', satellite: '#4fe3e3', 'seg-cw': '#2a8fb0', 'seg-phone': '#5fd39a' };

function hexToRgb(h) { const n = parseInt(h.slice(1), 16); return [(n >> 16) & 255, (n >> 8) & 255, n & 255]; }
function buildLut(stops) {
  const cs = stops.map(hexToRgb), lut = new Uint32Array(256), css = [];
  for (let i = 0; i < 256; i++) {
    const p = i / 255 * (cs.length - 1), k = Math.min(cs.length - 2, Math.floor(p)), t = p - k;
    const r = cs[k][0] + (cs[k + 1][0] - cs[k][0]) * t, g = cs[k][1] + (cs[k + 1][1] - cs[k][1]) * t, b = cs[k][2] + (cs[k + 1][2] - cs[k][2]) * t;
    lut[i] = (255 << 24) | (Math.round(b) << 16) | (Math.round(g) << 8) | Math.round(r);   // little-endian RGBA
    css.push(`rgb(${r | 0},${g | 0},${b | 0})`);
  }
  return { lut, css };
}

export class Scope {
  constructor(app, els) {
    this.app = app;
    Object.assign(this, els);           // spec, wf, overlay, stack
    this.gs = this.spec.getContext('2d');
    this.gw = this.wf.getContext('2d', { willReadFrequently: false });
    this.center = 0; this.rate = 0;
    this.vs = 0; this.ve = 0;           // view start / end (Hz)
    this.db = null; this.frameStart = 0; this.frameStop = 0;
    this.mode = localStorage.getItem('ss.view') || '2d';
    this.floor = -120; this.range = 70; this.autoRange = true;
    this.peak = null; this.avg = null; this.showPeak = false; this.showAvg = false; this.showSignals = true;
    this.hist = []; this.histMax = 46;
    this.markers = []; this.bandplan = [];
    this.setPalette(localStorage.getItem('ss.palette') || 'warden');
    this.dirty = true;
    this.sendView = throttle(() => this._sendView(), 120);
    this.bind();
    new ResizeObserver(() => this.resize()).observe(this.stack);
    const loop = () => { if (this.dirty) { this.dirty = false; this.draw(); } requestAnimationFrame(loop); };
    requestAnimationFrame(loop);
  }

  setPalette(name) {
    this.paletteName = PALETTES[name] ? name : 'warden';
    this.pal = buildLut(PALETTES[this.paletteName]);
    localStorage.setItem('ss.palette', this.paletteName);
    this.dirty = true;
  }
  setMode(m) {
    this.mode = m; localStorage.setItem('ss.view', m);
    this.stack.classList.toggle('mode-3d', m === '3d'); this.stack.classList.toggle('mode-wf', m === 'wf');
    this.resize();
  }

  // ------------------------------------------------------------ geometry
  resize() {
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    for (const c of [this.spec, this.wf]) {
      const w = Math.max(64, Math.round(c.clientWidth * dpr)), hh = Math.max(32, Math.round(c.clientHeight * dpr));
      if (c.width !== w || c.height !== hh) {
        if (c === this.wf && c.width > 1 && c.height > 1) {
          const tmp = document.createElement('canvas'); tmp.width = c.width; tmp.height = c.height;
          tmp.getContext('2d').drawImage(c, 0, 0);
          c.width = w; c.height = hh;
          this.gw.imageSmoothingEnabled = false;
          this.gw.drawImage(tmp, 0, 0, w, tmp.height * w / tmp.width);
        } else { c.width = w; c.height = hh; }
      }
    }
    this.dpr = dpr;
    this.row = this.gw.createImageData(this.wf.width, 1);
    this.row32 = new Uint32Array(this.row.data.buffer);
    this.sendView(); this.updateMarks(); this.dirty = true;
  }
  setSpan(center, rate) {
    const oldC = this.center, oldR = this.rate;
    this.center = center; this.rate = rate;
    const lo = center - rate / 2, hi = center + rate / 2;
    let w = this.ve - this.vs;
    if (!oldR || w <= 0 || w > rate || this.vs < lo || this.ve > hi) { this.setView(lo, hi); return; }
    if (oldC !== center) this.setView(this.vs, this.ve);
  }
  setView(a, b, keepWf = true) {
    const lo = this.center - this.rate / 2, hi = this.center + this.rate / 2;
    let w = clamp(b - a, Math.max(2000, this.rate / 2048), this.rate);
    a = clamp(a, lo, hi - w); b = a + w;
    if (keepWf && this.ve > this.vs) this.shiftWaterfall(this.vs, this.ve, a, b);
    this.vs = a; this.ve = b;
    this.hist = [];
    this.peak = null; this.avg = null;
    this.sendView(); this.updateMarks(); this.dirty = true;
    this.app.onViewChange?.();
  }
  shiftWaterfall(a0, b0, a1, b1) {
    const c = this.wf, w = c.width, hh = c.height;
    if (!w || !hh) return;
    const tmp = document.createElement('canvas'); tmp.width = w; tmp.height = hh;
    tmp.getContext('2d').drawImage(c, 0, 0);
    this.gw.fillStyle = '#02080c'; this.gw.fillRect(0, 0, w, hh);
    const sx = (a1 - a0) / (b0 - a0) * w, sw = (b1 - a1) / (b0 - a0) * w;
    this.gw.imageSmoothingEnabled = false;
    // draw the part of the old image that maps into the new view
    this.gw.drawImage(tmp, sx, 0, sw, hh, 0, 0, w, hh);
  }
  _sendView() {
    if (!this.ve) return;
    this.app.send({ t: 'view', start: this.vs, stop: this.ve, width: Math.min(2048, this.spec.width), fps: this.app.fps });
  }
  x2f(x) { return this.vs + (x / this.spec.clientWidth) * (this.ve - this.vs); }
  f2x(f) { return (f - this.vs) / (this.ve - this.vs) * this.spec.clientWidth; }
  zoom(factor, atF) {
    atF = atF ?? (this.vs + this.ve) / 2;
    const w = (this.ve - this.vs) * factor, p = (atF - this.vs) / (this.ve - this.vs);
    this.setView(atF - w * p, atF + w * (1 - p));
  }

  // ------------------------------------------------------------ data
  onFrame(start, stop, bins) {
    const n = bins.length;
    const db = new Float32Array(n);
    for (let i = 0; i < n; i++) db[i] = bins[i] * 0.625 - 160;
    this.db = db; this.frameStart = start; this.frameStop = stop;
    if (this.autoRange) {
      const s = Array.from(db).sort((a, b) => a - b);
      const nf = s[Math.floor(n * 0.25)], top = s[Math.floor(n * 0.998)];
      const tf = nf - 9, tr = clamp(top - nf + 22, 40, 110);
      this.floor += (tf - this.floor) * 0.08; this.range += (tr - this.range) * 0.05;
      this.app.onRangeChange?.(this.floor, this.range);
    }
    if (this.showPeak) {
      if (!this.peak || this.peak.length !== n) this.peak = db.slice();
      else for (let i = 0; i < n; i++) this.peak[i] = Math.max(this.peak[i] - 0.08, db[i]);
    }
    if (this.showAvg) {
      if (!this.avg || this.avg.length !== n) this.avg = db.slice();
      else for (let i = 0; i < n; i++) this.avg[i] += (db[i] - this.avg[i]) * 0.15;
    }
    if (this.mode === '3d') {
      const cols = Math.min(420, Math.round(this.spec.width / 3));
      const r = new Float32Array(cols);
      for (let i = 0; i < cols; i++) {
        const a = Math.floor(i / cols * n), b = Math.max(a + 1, Math.floor((i + 1) / cols * n));
        let m = -200; for (let k = a; k < b; k++) if (db[k] > m) m = db[k];
        r[i] = m;
      }
      this.hist.unshift(r); if (this.hist.length > this.histMax) this.hist.pop();
    }
    this.wfRow();
    this.dirty = true;
  }
  wfRow() {
    const c = this.wf, w = c.width, hh = c.height, db = this.db, n = db.length;
    if (!w || !this.row || this.row.width !== w) return;
    // scroll down by one row
    this.gw.drawImage(c, 0, 0, w, hh - 1, 0, 1, w, hh - 1);
    const fs = this.frameStart, fe = this.frameStop, span = this.ve - this.vs, lut = this.pal.lut;
    const k = 255 / this.range, fl = this.floor;
    for (let x = 0; x < w; x++) {
      const f = this.vs + (x + 0.5) / w * span;
      const i = Math.floor((f - fs) / (fe - fs) * n);
      if (i < 0 || i >= n) { this.row32[x] = 0xff0c0802; continue; }
      let v = (db[i] - fl) * k; v = v < 0 ? 0 : v > 255 ? 255 : v;
      this.row32[x] = lut[v | 0];
    }
    this.gw.putImageData(this.row, 0, 0);
  }

  // ------------------------------------------------------------ drawing
  y(db, H, top = 0) { return top + (1 - (db - this.floor) / this.range) * (H - top); }
  draw() {
    const g = this.gs, W = this.spec.width, H = this.spec.height, dpr = this.dpr || 1;
    g.clearRect(0, 0, W, H);
    const bg = g.createLinearGradient(0, 0, 0, H);
    bg.addColorStop(0, '#061722'); bg.addColorStop(1, '#020a0f');
    g.fillStyle = bg; g.fillRect(0, 0, W, H);
    const top = 16 * dpr, bottom = H - 16 * dpr;
    this.drawGrid(g, W, H, top, bottom, dpr);
    if (this.db) {
      if (this.mode === '3d') this.draw3d(g, W, bottom, top, dpr);
      else this.draw2d(g, W, bottom, top, dpr);
    }
    this.drawBandplan(g, W, dpr);
    this.drawMarkers(g, W, top, dpr);
    if (this.showSignals) this.drawSignals(g, W, top, bottom, dpr);
  }
  drawGrid(g, W, H, top, bottom, dpr) {
    g.font = `${10 * dpr}px JBMono, monospace`; g.textBaseline = 'middle';
    // dB lines
    g.strokeStyle = 'rgba(42,143,176,.13)'; g.fillStyle = 'rgba(142,166,180,.75)'; g.lineWidth = 1;
    const step = this.range > 80 ? 20 : 10;
    for (let d = Math.ceil(this.floor / step) * step; d < this.floor + this.range; d += step) {
      const yy = Math.round(this.y(d, bottom, top)) + .5;
      g.beginPath(); g.moveTo(0, yy); g.lineTo(W, yy); g.stroke();
      g.fillText(`${d}`, 4 * dpr, yy - 6 * dpr);
    }
    // frequency ticks
    const span = this.ve - this.vs; if (span <= 0) return;
    const raw = span / (W / dpr / 110), p = Math.pow(10, Math.floor(Math.log10(raw)));
    const st = [1, 2, 2.5, 5, 10].map(m => m * p).find(s => s >= raw) || 10 * p;
    const dec = st >= 1e6 ? 1 : st >= 1e5 ? 2 : st >= 1e4 ? 3 : st >= 1e3 ? 3 : st >= 100 ? 4 : 5;
    g.textAlign = 'center'; g.fillStyle = 'rgba(254,245,217,.7)';
    for (let f = Math.ceil(this.vs / st) * st; f < this.ve; f += st) {
      const xx = Math.round(this.f2x(f) * dpr) + .5;
      g.strokeStyle = 'rgba(42,143,176,.12)'; g.beginPath(); g.moveTo(xx, top); g.lineTo(xx, bottom); g.stroke();
      g.strokeStyle = 'rgba(230,181,79,.5)'; g.beginPath(); g.moveTo(xx, bottom); g.lineTo(xx, bottom + 4 * dpr); g.stroke();
      g.fillText((f / 1e6).toFixed(dec), xx, H - 6 * dpr);
    }
    g.textAlign = 'left';
  }
  traceX(i, n) { return ((this.frameStart + (i + 0.5) / n * (this.frameStop - this.frameStart)) - this.vs) / (this.ve - this.vs) * this.spec.width; }
  draw2d(g, W, bottom, top, dpr) {
    const db = this.db, n = db.length;
    const path = new Path2D();
    path.moveTo(this.traceX(0, n), bottom);
    for (let i = 0; i < n; i++) path.lineTo(this.traceX(i, n), this.y(db[i], bottom, top));
    path.lineTo(this.traceX(n - 1, n), bottom); path.closePath();
    const fill = g.createLinearGradient(0, top, 0, bottom);
    const css = this.pal.css;
    fill.addColorStop(0, css[250].replace('rgb', 'rgba').replace(')', ',0.85)'));
    fill.addColorStop(0.35, css[200].replace('rgb', 'rgba').replace(')', ',0.55)'));
    fill.addColorStop(0.7, css[120].replace('rgb', 'rgba').replace(')', ',0.35)'));
    fill.addColorStop(1, css[40].replace('rgb', 'rgba').replace(')', ',0.15)'));
    g.fillStyle = fill; g.fill(path);
    g.save(); g.shadowColor = 'rgba(248,173,43,.55)'; g.shadowBlur = 6 * dpr;
    g.strokeStyle = '#fef5d9'; g.lineWidth = 1.1 * dpr;
    const line = new Path2D();
    for (let i = 0; i < n; i++) { const X = this.traceX(i, n), Y = this.y(db[i], bottom, top); i ? line.lineTo(X, Y) : line.moveTo(X, Y); }
    g.stroke(line); g.restore();
    for (const [arr, col] of [[this.showAvg && this.avg, 'rgba(95,211,154,.9)'], [this.showPeak && this.peak, 'rgba(248,173,43,.75)']]) {
      if (!arr || arr.length !== n) continue;
      g.strokeStyle = col; g.lineWidth = 1 * dpr; g.beginPath();
      for (let i = 0; i < n; i++) { const X = this.traceX(i, n), Y = this.y(arr[i], bottom, top); i ? g.lineTo(X, Y) : g.moveTo(X, Y); }
      g.stroke();
    }
  }
  draw3d(g, W, bottom, top, dpr) {
    const rows = this.hist; if (!rows.length) return;
    const H = bottom - top, cols = rows[0].length, depthH = H * 0.5, ampH = H * 0.55;
    const css = this.pal.css;
    for (let r = rows.length - 1; r >= 0; r--) {
      const row = rows[r]; if (row.length !== cols) continue;
      const d = r / this.histMax, s = 1 - 0.32 * d, base = bottom - d * depthH, cx = W / 2;
      const amp = ampH * s;
      const grad = g.createLinearGradient(0, base, 0, base - amp);
      grad.addColorStop(0, css[25]); grad.addColorStop(0.25, css[90]); grad.addColorStop(0.55, css[170]);
      grad.addColorStop(0.8, css[225]); grad.addColorStop(1, css[255]);
      g.beginPath();
      g.moveTo(cx + (0 - cx) * s, base);
      for (let i = 0; i < cols; i++) {
        const x = cx + ((i + 0.5) / cols * W - cx) * s;
        const v = clamp((row[i] - this.floor) / this.range, 0, 1.05);
        g.lineTo(x, base - v * amp);
      }
      g.lineTo(cx + (W - cx) * s, base); g.closePath();
      g.globalAlpha = 0.95 - d * 0.55;
      g.fillStyle = grad; g.fill();
      g.strokeStyle = r === 0 ? '#fef5d9' : `rgba(254,245,217,${0.35 - d * 0.3})`; g.lineWidth = (r === 0 ? 1.2 : 0.6) * dpr; g.stroke();
    }
    g.globalAlpha = 1;
  }
  drawBandplan(g, W, dpr) {
    const hh = 12 * dpr;
    g.fillStyle = 'rgba(3,11,16,.85)'; g.fillRect(0, 0, W, hh + 2 * dpr);
    g.font = `600 ${9 * dpr}px Inter, sans-serif`; g.textBaseline = 'middle';
    const ordered = this.bandplan.filter(b => !b.seg).concat(this.bandplan.filter(b => b.seg));
    for (const b of ordered) {
      if (b.hi < this.vs || b.lo > this.ve) continue;
      if (b.seg) {
        const x0 = Math.max(0, this.f2x(b.lo) * dpr), x1 = Math.min(W, this.f2x(b.hi) * dpr), col = BAND_COLORS[b.kind];
        g.fillStyle = col + '55'; g.fillRect(x0, hh - 3 * dpr, x1 - x0, 5 * dpr);
        if (x1 - x0 > 90 * dpr) { g.fillStyle = col; g.textAlign = 'center'; g.fillText(b.name, (x0 + x1) / 2, hh / 2 + 1 * dpr); g.textAlign = 'left'; }
        continue;
      }
      const x0 = Math.max(0, this.f2x(b.lo) * dpr), x1 = Math.min(W, this.f2x(b.hi) * dpr);
      const col = BAND_COLORS[b.kind] || '#8ea6b4';
      g.fillStyle = col + '40'; g.fillRect(x0, 1 * dpr, x1 - x0, hh);
      g.fillStyle = col; g.fillRect(x0, hh, x1 - x0, 2 * dpr);
      if (x1 - x0 > 40 * dpr) { g.fillStyle = '#fef5d9'; g.fillText(b.name, x0 + 4 * dpr, hh / 2 + 1 * dpr); }
    }
  }
  drawMarkers(g, W, top, dpr) {
    if (!this.markers.length) return;
    g.font = `600 ${9.5 * dpr}px Inter, sans-serif`; g.textBaseline = 'top';
    let lastX = -1e9;
    const vis = this.markers.filter(m => m.freq >= this.vs && m.freq <= this.ve).sort((a, b) => a.freq - b.freq);
    for (const m of vis) {
      const x = this.f2x(m.freq) * dpr;
      g.fillStyle = m.color || '#e6b54f';
      g.beginPath(); g.moveTo(x, top + 8 * dpr); g.lineTo(x - 4 * dpr, top); g.lineTo(x + 4 * dpr, top); g.closePath(); g.fill();
      g.strokeStyle = (m.color || '#e6b54f') + '55'; g.setLineDash([2 * dpr, 3 * dpr]);
      g.beginPath(); g.moveTo(x, top + 8 * dpr); g.lineTo(x, top + 30 * dpr); g.stroke(); g.setLineDash([]);
      if (x - lastX > 70 * dpr && vis.length < 80) {
        const t = (m.label || '').slice(0, 16);
        g.fillStyle = 'rgba(3,11,16,.75)'; const tw = g.measureText(t).width;
        g.fillRect(x + 4 * dpr, top + 9 * dpr, tw + 6 * dpr, 13 * dpr);
        g.fillStyle = m.color || '#e6b54f'; g.fillText(t, x + 7 * dpr, top + 11 * dpr);
        lastX = x + tw;
      }
    }
  }
  drawSignals(g, W, top, bottom, dpr) {
    const sig = this.app.signals || [];
    g.fillStyle = 'rgba(95,211,154,.85)';
    for (const s of sig) {
      if (s.freq < this.vs || s.freq > this.ve) continue;
      const x = this.f2x(s.freq) * dpr, yy = Math.max(top + 2 * dpr, this.y(s.peak, bottom, top) - 10 * dpr);
      g.beginPath(); g.moveTo(x, yy + 5 * dpr); g.lineTo(x - 3.5 * dpr, yy); g.lineTo(x + 3.5 * dpr, yy); g.closePath(); g.fill();
    }
  }

  // ------------------------------------------------------------ VFO marks (DOM)
  updateMarks() {
    const ov = this.overlay; if (!ov || !this.ve) return;
    const vfos = this.app.vfos || [];
    const keep = new Set();
    for (const v of vfos) {
      keep.add(String(v.id));
      let el = ov.querySelector(`[data-vfo="${v.id}"]`);
      if (!el) {
        el = document.createElement('div'); el.className = 'vfo-mark'; el.dataset.vfo = v.id;
        el.innerHTML = '<div class="band"></div><div class="edge lo"></div><div class="edge hi"></div><div class="line"></div><div class="tag"></div>';
        ov.append(el);
      }
      const mine = this.app.isMine(v);
      el.classList.toggle('other', v.id !== this.app.activeId);
      el.style.display = mine || v.id === this.app.activeId ? '' : 'none';
      const x = this.f2x(v.freq), xl = this.f2x(v.freq + v.lo), xh = this.f2x(v.freq + v.hi);
      el.style.left = '0px'; el.style.width = '100%';
      const band = el.querySelector('.band'); band.style.left = `${Math.min(xl, xh)}px`; band.style.width = `${Math.max(2, Math.abs(xh - xl))}px`;
      el.querySelector('.edge.lo').style.left = `${xl}px`; el.querySelector('.edge.hi').style.left = `${xh}px`;
      el.querySelector('.line').style.left = `${x}px`;
      const tag = el.querySelector('.tag'); tag.style.left = `${x}px`; tag.textContent = `${v.id} ${v.mode}`;
    }
    for (const el of [...ov.children]) if (!keep.has(el.dataset.vfo)) el.remove();
    const span = this.ve - this.vs;
    this.app.$spanLabel.textContent = `${fmtHz(span)} span · ${fmtHz(span / (this.spec.width / (this.dpr || 1)))}/px`;
  }

  // ------------------------------------------------------------ interaction
  bind() {
    const st = this.stack;
    const pts = new Map();
    let drag = null;
    const fAt = e => this.x2f(e.clientX - st.getBoundingClientRect().left);
    st.addEventListener('pointerdown', e => {
      st.setPointerCapture(e.pointerId);
      pts.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (pts.size === 2) {
        const [a, b] = [...pts.values()];
        drag = { kind: 'pinch', d0: Math.abs(a.x - b.x), vs: this.vs, ve: this.ve, mid: this.x2f((a.x + b.x) / 2 - st.getBoundingClientRect().left) };
        return;
      }
      const t = e.target;
      const v = this.app.active();
      if (t.classList.contains('edge') && v && +t.parentElement.dataset.vfo === v.id) drag = { kind: t.classList.contains('lo') ? 'lo' : 'hi', v };
      else if (t.classList.contains('band')) {
        const vid = +t.parentElement.dataset.vfo;
        if (vid !== this.app.activeId) this.app.selectVfo(vid);
        drag = { kind: 'vfo', x0: e.clientX, f0: this.app.active()?.freq, moved: false };
      } else drag = { kind: 'pending', x0: e.clientX, y0: e.clientY, vs: this.vs, ve: this.ve, t0: performance.now() };
    });
    st.addEventListener('pointermove', e => {
      const rect = st.getBoundingClientRect();
      if (e.pointerType === 'mouse') {
        const f = fAt(e);
        let dbv = '';
        if (this.db) { const i = Math.floor((f - this.frameStart) / (this.frameStop - this.frameStart) * this.db.length); if (i >= 0 && i < this.db.length) dbv = ` · ${this.db[i].toFixed(1)} dB`; }
        this.app.$cursor.textContent = `${(f / 1e6).toFixed(5)} MHz${dbv}`;
      }
      if (!pts.has(e.pointerId)) return;
      pts.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (!drag) return;
      if (drag.kind === 'pinch' && pts.size === 2) {
        const [a, b] = [...pts.values()], d = Math.max(20, Math.abs(a.x - b.x));
        const w = (drag.ve - drag.vs) * drag.d0 / d, p = (drag.mid - drag.vs) / (drag.ve - drag.vs);
        this.setView(drag.mid - w * p, drag.mid + w * (1 - p));
        return;
      }
      if (drag.kind === 'pending' && Math.abs(e.clientX - drag.x0) > 6) drag.kind = 'pan';
      if (drag.kind === 'pan') {
        const dHz = (e.clientX - drag.x0) / rect.width * (drag.ve - drag.vs);
        this.setView(drag.vs - dHz, drag.ve - dHz);
      } else if (drag.kind === 'lo' || drag.kind === 'hi') {
        const v = drag.v, off = Math.round((fAt(e) - v.freq) / 10) * 10;
        if (drag.kind === 'lo') this.app.setFilter(Math.min(off, v.hi - 100), v.hi);
        else this.app.setFilter(v.lo, Math.max(off, v.lo + 100));
      } else if (drag.kind === 'vfo') {
        const dHz = (e.clientX - drag.x0) / rect.width * (this.ve - this.vs);
        if (Math.abs(e.clientX - drag.x0) > 3) { drag.moved = true; this.app.tune(this.app.snap(drag.f0 + dHz), { live: true }); }
      }
    });
    const end = e => {
      if (!pts.has(e.pointerId)) return;
      pts.delete(e.pointerId);
      if (drag && drag.kind === 'pending' && pts.size === 0) {
        const f = fAt(e);
        this.app.tune(this.app.snapToSignal(f));
      }
      if (pts.size === 0) drag = null;
    };
    st.addEventListener('pointerup', end);
    st.addEventListener('pointercancel', end);
    st.addEventListener('pointerleave', () => { this.app.$cursor.textContent = ''; });
    st.addEventListener('wheel', e => {
      e.preventDefault();
      if (e.ctrlKey || e.metaKey) this.zoom(e.deltaY > 0 ? 1.25 : 0.8, fAt(e));
      else if (e.shiftKey) { const w = this.ve - this.vs, d = (e.deltaY || e.deltaX) > 0 ? w * 0.1 : -w * 0.1; this.setView(this.vs + d, this.ve + d); }
      else this.app.stepTune(e.deltaY > 0 ? -1 : 1);
    }, { passive: false });
    st.addEventListener('dblclick', e => { this.app.send({ t: 'center', freq: fAt(e) }); });
  }
}
