// Analog S-meter drawn in the Signal Warden sunset colours.
// Needle shows signal above the noise floor in S-units (S1 = floor, 6 dB per unit, S9 = +48 dB).
export class SMeter {
  constructor(canvas) {
    this.c = canvas;
    this.g = canvas.getContext('2d');
    this.val = 0; this.target = 0; this.peak = 0; this.peakT = 0;
    this.text = '';
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = 380 * dpr; canvas.height = 150 * dpr;
    this.g.scale(dpr, dpr);
    this.face = this.drawFace();
    const loop = () => { this.frame(); requestAnimationFrame(loop); };
    requestAnimationFrame(loop);
  }
  set(snrDb, text) {
    // 0..1 position: S1 at 0, S9 at 0.62, S9+60 at 1
    let p;
    if (snrDb <= 48) p = Math.max(0, snrDb) / 48 * 0.62;
    else p = 0.62 + Math.min(60, snrDb - 48) / 60 * 0.38;
    this.target = p;
    this.text = text;
  }
  drawFace() {
    const off = document.createElement('canvas');
    off.width = 380; off.height = 150;
    const g = off.getContext('2d');
    const W = 380, H = 150;
    const grd = g.createLinearGradient(0, 0, 0, H);
    grd.addColorStop(0, '#ffe7a8'); grd.addColorStop(0.55, '#f8b84a'); grd.addColorStop(1, '#d88d22');
    g.fillStyle = grd;
    roundRect(g, 3, 3, W - 6, H - 6, 14); g.fill();
    g.strokeStyle = '#7a4d10'; g.lineWidth = 2; g.stroke();
    // inner bezel glow
    const rg = g.createRadialGradient(W / 2, H * 1.3, 20, W / 2, H * 1.3, W * 0.8);
    rg.addColorStop(0, 'rgba(255,255,255,0.35)'); rg.addColorStop(1, 'rgba(255,255,255,0)');
    g.fillStyle = rg; roundRect(g, 3, 3, W - 6, H - 6, 14); g.fill();
    const cx = W / 2, cy = H + 62, R = 175;
    const a0 = -Math.PI / 2 - 0.62, a1 = -Math.PI / 2 + 0.62;
    const ang = p => a0 + (a1 - a0) * p;
    // arcs
    g.lineCap = 'butt';
    g.lineWidth = 3; g.strokeStyle = '#0a2232';
    g.beginPath(); g.arc(cx, cy, R, a0, ang(0.62)); g.stroke();
    g.strokeStyle = '#b3261e'; g.lineWidth = 5;
    g.beginPath(); g.arc(cx, cy, R, ang(0.62), a1); g.stroke();
    // ticks and labels
    g.font = '700 13px Inter, sans-serif'; g.textAlign = 'center'; g.textBaseline = 'middle';
    for (let s = 1; s <= 9; s++) {
      const p = (s - 1) / 8 * 0.62, a = ang(p);
      const r1 = R - (s % 2 ? 13 : 9);
      g.strokeStyle = '#0a2232'; g.lineWidth = 2;
      g.beginPath(); g.moveTo(cx + Math.cos(a) * R, cy + Math.sin(a) * R); g.lineTo(cx + Math.cos(a) * r1, cy + Math.sin(a) * r1); g.stroke();
      if (s % 2) { g.fillStyle = '#0a2232'; g.fillText(String(s), cx + Math.cos(a) * (R - 26), cy + Math.sin(a) * (R - 26)); }
    }
    for (const [db, lab] of [[20, '+20'], [40, '+40'], [60, '+60']]) {
      const a = ang(0.62 + db / 60 * 0.38);
      g.strokeStyle = '#b3261e'; g.lineWidth = 2;
      g.beginPath(); g.moveTo(cx + Math.cos(a) * R, cy + Math.sin(a) * R); g.lineTo(cx + Math.cos(a) * (R - 12), cy + Math.sin(a) * (R - 12)); g.stroke();
      g.fillStyle = '#b3261e'; g.font = '700 11px Inter, sans-serif'; g.fillText(lab, cx + Math.cos(a) * (R - 26), cy + Math.sin(a) * (R - 26));
    }
    g.fillStyle = '#0a2232'; g.font = '900 italic 15px Exo2, sans-serif'; g.textAlign = 'left'; g.fillText('S', 16, 22);
    g.font = '800 italic 10px Exo2, sans-serif'; g.textAlign = 'right'; g.fillStyle = 'rgba(10,34,50,.7)';
    g.fillText('SIGNAL WARDEN', W - 16, 22);
    this.geo = { cx, cy, R, ang };
    return off;
  }
  frame() {
    const g = this.g, W = 380, H = 150;
    this.val += (this.target - this.val) * (this.target > this.val ? 0.45 : 0.12);
    const now = performance.now();
    if (this.val > this.peak || now - this.peakT > 1800) { this.peak = this.val; this.peakT = now; }
    g.clearRect(0, 0, W, H);
    g.drawImage(this.face, 0, 0);
    const { cx, cy, R, ang } = this.geo;
    // peak ghost
    let a = ang(Math.min(1.02, this.peak));
    g.strokeStyle = 'rgba(179,38,30,.45)'; g.lineWidth = 2;
    g.beginPath(); g.moveTo(cx + Math.cos(a) * (R - 70), cy + Math.sin(a) * (R - 70)); g.lineTo(cx + Math.cos(a) * (R + 4), cy + Math.sin(a) * (R + 4)); g.stroke();
    // needle
    a = ang(Math.min(1.02, this.val));
    g.shadowColor = 'rgba(0,0,0,.4)'; g.shadowBlur = 4; g.shadowOffsetY = 2;
    g.strokeStyle = '#071723'; g.lineWidth = 3;
    g.beginPath(); g.moveTo(cx + Math.cos(a) * (R - 92), cy + Math.sin(a) * (R - 92)); g.lineTo(cx + Math.cos(a) * (R + 6), cy + Math.sin(a) * (R + 6)); g.stroke();
    g.shadowColor = 'transparent';
    g.fillStyle = '#071723'; g.font = '600 12px JBMono, monospace'; g.textAlign = 'center';
    g.fillText(this.text || '', W / 2, H - 16);
  }
}

function roundRect(g, x, y, w, h, r) {
  g.beginPath(); g.moveTo(x + r, y); g.arcTo(x + w, y, x + w, y + h, r); g.arcTo(x + w, y + h, x, y + h, r);
  g.arcTo(x, y + h, x, y, r); g.arcTo(x, y, x + w, y, r); g.closePath();
}
