// Audio playback: schedules PCM chunks from the server with a small jitter buffer.
// Works on plain http:// LAN pages (no AudioWorklet needed).
export class AudioOut {
  constructor() {
    this.ctx = null;
    this.next = new Map();
    this.gains = new Map();
    this.master = null;
    this.recDest = null;
    this.level = new Map();
    this.muted = false;
    this.latency = 0.16;
  }
  start() {
    if (this.ctx) { this.ctx.resume(); return; }
    const AC = window.AudioContext || window.webkitAudioContext;
    this.ctx = new AC({ latencyHint: 'interactive' });
    this.master = this.ctx.createGain();
    this.master.connect(this.ctx.destination);
    try { this.recDest = this.ctx.createMediaStreamDestination(); this.master.connect(this.recDest); } catch { }
    // iOS needs a sound in the gesture to unlock
    const b = this.ctx.createBuffer(1, 1, 22050); const s = this.ctx.createBufferSource(); s.buffer = b; s.connect(this.master); s.start(0);
  }
  get running() { return this.ctx && this.ctx.state === 'running'; }
  setMuted(m) { this.muted = m; if (this.master) this.master.gain.value = m ? 0 : 1; }
  node(vid) {
    let g = this.gains.get(vid);
    if (!g) { g = this.ctx.createGain(); g.connect(this.master); this.gains.set(vid, g); }
    return g;
  }
  setVfoGain(vid, v) { if (this.ctx) this.node(vid).gain.value = v; }
  play(vid, rate, pcm) {
    if (!this.ctx) return;
    const n = pcm.length;
    if (!n) return;
    const buf = this.ctx.createBuffer(1, n, rate);
    const ch = buf.getChannelData(0);
    let peak = 0;
    for (let i = 0; i < n; i++) { const v = pcm[i] / 32768; ch[i] = v; const a = v < 0 ? -v : v; if (a > peak) peak = a; }
    this.level.set(vid, Math.max(peak, (this.level.get(vid) || 0) * 0.8));
    const src = this.ctx.createBufferSource();
    src.buffer = buf;
    src.connect(this.node(vid));
    const now = this.ctx.currentTime;
    let t = this.next.get(vid) || 0;
    if (t < now + 0.02 || t > now + 1.2) t = now + this.latency;   // (re)fill the jitter buffer
    src.start(t);
    this.next.set(vid, t + n / rate);
  }
  drop(vid) { this.next.delete(vid); const g = this.gains.get(vid); if (g) { g.disconnect(); this.gains.delete(vid); } }
}
