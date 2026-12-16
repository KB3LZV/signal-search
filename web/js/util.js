// Small shared helpers
export const $ = (s, el = document) => el.querySelector(s);
export const $$ = (s, el = document) => [...el.querySelectorAll(s)];

export function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'html') el.innerHTML = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const c of kids.flat()) if (c != null && c !== false) el.append(c.nodeType ? c : document.createTextNode(String(c)));
  return el;
}

export function esc(s) { return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])); }

export function fmtFreq(hz, digits) {
  if (hz == null || isNaN(hz)) return '—';
  const mhz = hz / 1e6;
  if (digits == null) digits = Math.abs(hz % 1000) < 0.5 ? 3 : (Math.abs(hz % 100) < 0.5 ? 4 : (Math.abs(hz % 10) < 0.5 ? 5 : 6));
  return mhz.toFixed(digits);
}
export function fmtHz(hz) {
  const a = Math.abs(hz);
  if (a >= 1e6) return (hz / 1e6).toFixed(a % 1e6 ? 3 : 0) + ' MHz';
  if (a >= 1e3) return (hz / 1e3).toFixed(a % 1e3 ? (a % 100 ? 2 : 1) : 0) + ' kHz';
  return Math.round(hz) + ' Hz';
}
export function fmtBytes(b) {
  if (b > 1e9) return (b / 1e9).toFixed(2) + ' GB';
  if (b > 1e6) return (b / 1e6).toFixed(1) + ' MB';
  return Math.round(b / 1e3) + ' kB';
}
export function parseFreq(s, ref) {
  s = String(s).trim().toLowerCase().replace(/,/g, '').replace(/\s+/g, '');
  const m = s.match(/^([0-9]*\.?[0-9]+)(g|m|k|hz)?(hz)?$/);
  if (!m) return null;
  let v = parseFloat(m[1]);
  const u = m[2];
  if (u === 'g') v *= 1e9;
  else if (u === 'm') v *= 1e6;
  else if (u === 'k') v *= 1e3;
  else if (u === 'hz') v *= 1;
  else if (v < 30) v *= 1e6;           // bare number: < 30 => MHz (HF)
  else if (v < 3000 && s.includes('.')) v *= 1e6;
  else if (v < 3000) v *= 1e6;         // 146 -> MHz
  else if (v < 3e6) v *= 1e3;          // 7074 -> kHz
  return Math.round(v);
}

let toastT;
export function toast(msg, err = false, ms = 2800) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.classList.toggle('err', !!err);
  t.classList.add('show');
  clearTimeout(toastT);
  toastT = setTimeout(() => t.classList.remove('show'), ms);
}

export async function api(path, opts = {}) {
  const o = { headers: {}, ...opts };
  if (o.json !== undefined) { o.body = JSON.stringify(o.json); o.headers['Content-Type'] = 'application/json'; o.method = o.method || 'POST'; }
  const r = await fetch(path, o);
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
  return r.json();
}

export const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
export const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };
export const throttle = (fn, ms) => { let last = 0, t; return (...a) => { const n = performance.now(); clearTimeout(t); if (n - last >= ms) { last = n; fn(...a); } else t = setTimeout(() => { last = performance.now(); fn(...a); }, ms - (n - last)); }; };

// suggested mode for a frequency (used by sweeps, search results and auto sideband)
export function suggestMode(f, bandplan) {
  const hits = (bandplan || []).filter(b => f >= b.lo && f <= b.hi);
  if (hits.some(b => b.kind === 'seg-cw')) return 'CW';
  if (hits.some(b => b.kind === 'seg-phone')) return (f < 10e6 && !(f >= 5.3e6 && f <= 5.41e6)) ? 'LSB' : 'USB';
  const k = hits.map(b => b.kind);
  if (k.includes('broadcast')) return f > 80e6 ? 'WFM' : 'AM';
  if (k.includes('aviation') || k.includes('cb')) return 'AM';
  if (f < 30e6) return (f < 10e6 && !(f >= 5.3e6 && f <= 5.41e6)) ? 'LSB' : 'USB';
  if (f >= 50e6 && f < 50.3e6 || f >= 144e6 && f < 144.3e6 || f >= 432e6 && f < 432.3e6) return 'USB';
  return 'NFM';
}
