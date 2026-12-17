// Rotary tuning knob (drag in a circle, mouse wheel, or arrow keys) in the Signal Warden style.
// Every 12 degrees of rotation is one tuning step; fast spins add acceleration.
export class Knob {
  constructor(canvas, onStep) {
    this.c = canvas;
    this.g = canvas.getContext('2d');
    this.onStep = onStep;
    this.angle = -Math.PI / 2;
    this.acc = 0;
    this.lastMove = 0;
    this.size();
    new ResizeObserver(() => this.size()).observe(canvas);
    this.bind();
  }
  size() {
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const s = Math.max(60, Math.min(this.c.clientWidth, this.c.clientHeight) || 120);
    this.c.width = this.c.height = Math.round(s * dpr);
    this.draw();
  }
  bind() {
    const c = this.c;
    let last = null;
    const ang = e => {
      const r = c.getBoundingClientRect();
      return Math.atan2(e.clientY - (r.top + r.height / 2), e.clientX - (r.left + r.width / 2));
    };
    c.addEventListener('pointerdown', e => { c.setPointerCapture(e.pointerId); last = ang(e); c.classList.add('turning'); e.preventDefault(); });
    c.addEventListener('pointermove', e => {
      if (last == null) return;
      const a = ang(e);
      let d = a - last;
      if (d > Math.PI) d -= 2 * Math.PI;
      if (d < -Math.PI) d += 2 * Math.PI;
      last = a;
      this.turn(d, e.shiftKey);
    });
    const up = () => { last = null; c.classList.remove('turning'); };
    c.addEventListener('pointerup', up);
    c.addEventListener('pointercancel', up);
    c.addEventListener('wheel', e => { e.preventDefault(); this.click(e.deltaY < 0 ? 1 : -1, e.shiftKey); }, { passive: false });
    c.addEventListener('keydown', e => {
      if (e.key === 'ArrowUp' || e.key === 'ArrowRight') { this.click(1, e.shiftKey); e.preventDefault(); e.stopPropagation(); }
      if (e.key === 'ArrowDown' || e.key === 'ArrowLeft') { this.click(-1, e.shiftKey); e.preventDefault(); e.stopPropagation(); }
    });
  }
  click(dir, big) { this.angle += dir * (Math.PI / 15); this.draw(); this.onStep(dir * (big ? 10 : 1)); }
  turn(d, big) {
    this.angle += d;
    this.acc += d;
    const now = performance.now();
    const speed = Math.abs(d) / Math.max(8, now - this.lastMove) * 1000;   // rad/s
    this.lastMove = now;
    const per = Math.PI / 15;                 // 12 degrees per step
    let n = 0;
    while (this.acc >= per) { this.acc -= per; n++; }
    while (this.acc <= -per) { this.acc += per; n--; }
    if (n) {
      const accel = speed > 12 ? 5 : speed > 7 ? 2 : 1;   // spin fast to cover the band quickly
      this.onStep(n * accel * (big ? 10 : 1));
    }
    this.draw();
  }
  draw() {
    const g = this.g, W = this.c.width, R = W / 2;
    g.clearRect(0, 0, W, W);
    g.save(); g.translate(R, R);
    // outer gold bezel
    let gr = g.createLinearGradient(-R, -R, R, R);
    gr.addColorStop(0, '#ffe7a8'); gr.addColorStop(0.45, '#e6b54f'); gr.addColorStop(1, '#8a5a14');
    g.fillStyle = gr; g.beginPath(); g.arc(0, 0, R * 0.98, 0, Math.PI * 2); g.fill();
    // scale ticks on the bezel
    g.strokeStyle = 'rgba(7,23,35,.75)'; g.lineWidth = Math.max(1, R * 0.02);
    for (let i = 0; i < 40; i++) {
      const a = i / 40 * Math.PI * 2, r1 = R * 0.94, r2 = R * (i % 5 ? 0.89 : 0.85);
      g.beginPath(); g.moveTo(Math.cos(a) * r1, Math.sin(a) * r1); g.lineTo(Math.cos(a) * r2, Math.sin(a) * r2); g.stroke();
    }
    // knob body
    gr = g.createRadialGradient(-R * 0.3, -R * 0.35, R * 0.1, 0, 0, R * 0.8);
    gr.addColorStop(0, '#2b6f8f'); gr.addColorStop(0.55, '#0e3047'); gr.addColorStop(1, '#04121b');
    g.fillStyle = gr; g.beginPath(); g.arc(0, 0, R * 0.8, 0, Math.PI * 2); g.fill();
    g.strokeStyle = 'rgba(254,245,217,.25)'; g.lineWidth = Math.max(1, R * 0.015); g.stroke();
    // finger grip dimples (rotate with the knob)
    for (let i = 0; i < 18; i++) {
      const a = this.angle + i / 18 * Math.PI * 2;
      g.fillStyle = 'rgba(0,0,0,.35)';
      g.beginPath(); g.arc(Math.cos(a) * R * 0.67, Math.sin(a) * R * 0.67, R * 0.045, 0, Math.PI * 2); g.fill();
      g.fillStyle = 'rgba(254,245,217,.10)';
      g.beginPath(); g.arc(Math.cos(a) * R * 0.67 - R * 0.01, Math.sin(a) * R * 0.67 - R * 0.012, R * 0.03, 0, Math.PI * 2); g.fill();
    }
    // centre cap with sheen
    gr = g.createRadialGradient(-R * 0.12, -R * 0.15, R * 0.02, 0, 0, R * 0.42);
    gr.addColorStop(0, '#3d86a8'); gr.addColorStop(1, '#0a2434');
    g.fillStyle = gr; g.beginPath(); g.arc(0, 0, R * 0.42, 0, Math.PI * 2); g.fill();
    // glowing indicator
    const a = this.angle;
    g.shadowColor = '#f8ad2b'; g.shadowBlur = R * 0.25;
    g.fillStyle = '#ffd27a';
    g.beginPath(); g.arc(Math.cos(a) * R * 0.55, Math.sin(a) * R * 0.55, R * 0.075, 0, Math.PI * 2); g.fill();
    g.restore();
  }
}
