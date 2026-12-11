// A viewer for one grey image at full resolution (the reader's grading page): the image as the
// console displayed it (16-bit, GET /api/grading/images/{id}/pixels), drawn through a window/level
// look-up table, with zoom and pan.
//
//   wheel            zoom about the pointer
//   drag             pan
//   right-drag       window (left-right: width) / level (up-down: centre); also Shift+drag
//   double-click     fit, and the window reset
// Touch: pinch zooms (and pans with the fingers), one finger pans, hold still then drag (or the
// W/L mode) windows, double tap fits.
//
// The full-resolution image is kept windowed in an off-screen canvas; zoom and pan only redraw it.
import { h } from '../core/dom.js';

const FULL = 65536;

export function iqViewer() {
  const canvas = h('canvas', { class: 'iqv-canvas', 'aria-label': 'The image; drag to pan, wheel or pinch to zoom, right-drag or hold-then-drag to window' });
  const readout = h('span', { class: 'iqv-readout mono small' });
  const wrap = h('div', { class: 'iqv' }, canvas, readout);
  const off = document.createElement('canvas');
  let img = null;           // { rows, cols, data }
  let win = { c: FULL / 2, w: FULL };
  let view = { s: 1, x: 0, y: 0 };  // image pixel → device pixel: x' = s*x + view.x
  let frame = 0, lutDirty = true;

  const dpr = () => window.devicePixelRatio || 1;

  function sizeCanvas() {
    const r = wrap.getBoundingClientRect();
    const w = Math.max(1, Math.round(r.width * dpr())), hh = Math.max(1, Math.round(r.height * dpr()));
    if (canvas.width !== w || canvas.height !== hh) { canvas.width = w; canvas.height = hh; }
  }

  function applyLut() {
    const { rows, cols, data } = img;
    const lut = new Uint8ClampedArray(FULL);
    const lo = win.c - win.w / 2, k = 255 / Math.max(1, win.w);
    for (let v = 0; v < FULL; v++) lut[v] = (v - lo) * k;
    const ctx = off.getContext('2d');
    const out = ctx.createImageData(cols, rows);
    const px = new Uint32Array(out.data.buffer);
    for (let i = 0, n = data.length; i < n; i++) { const g = lut[data[i]]; px[i] = 0xff000000 | (g << 16) | (g << 8) | g; }
    ctx.putImageData(out, 0, 0);
    lutDirty = false;
  }

  function draw() {
    frame = 0;
    sizeCanvas();
    const ctx = canvas.getContext('2d');
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.fillStyle = '#000';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    if (!img) return;
    if (lutDirty) applyLut();
    ctx.imageSmoothingEnabled = view.s < 4;
    ctx.imageSmoothingQuality = 'high';
    ctx.setTransform(view.s, 0, 0, view.s, view.x, view.y);
    ctx.drawImage(off, 0, 0);
    const pct = Math.round(view.s * 100);
    readout.textContent = `${pct === 100 ? '1:1' : `${pct} %`} · W ${Math.round(win.w / 655.36)} % L ${Math.round(win.c / 655.36)} %`;
  }
  const redraw = () => { if (!frame) frame = requestAnimationFrame(draw); };

  function fit() {
    if (!img) return;
    sizeCanvas();
    const s = Math.min(canvas.width / img.cols, canvas.height / img.rows);
    view = { s, x: (canvas.width - s * img.cols) / 2, y: (canvas.height - s * img.rows) / 2 };
    redraw();
  }
  function actual() {  // one image pixel per screen pixel, about the centre
    if (!img) return;
    const cx = canvas.width / 2, cy = canvas.height / 2;
    const ix = (cx - view.x) / view.s, iy = (cy - view.y) / view.s;
    view = { s: 1, x: cx - ix, y: cy - iy };
    redraw();
  }
  function resetWindow() { win = { c: FULL / 2, w: FULL }; lutDirty = true; redraw(); }

  canvas.addEventListener('wheel', (ev) => {
    if (!img) return;
    ev.preventDefault();
    const r = canvas.getBoundingClientRect();
    const px = (ev.clientX - r.left) * dpr(), py = (ev.clientY - r.top) * dpr();
    const f = Math.exp(-ev.deltaY * (ev.deltaMode === 1 ? 0.05 : 0.0015));
    const s = Math.min(16, Math.max(0.02, view.s * f));
    view = { s, x: px - (px - view.x) * (s / view.s), y: py - (py - view.y) * (s / view.s) };
    redraw();
  }, { passive: false });

  // Pointers (mouse, pen, fingers). One pointer drags: pan, or window/level (right button,
  // Shift, the touch W/L mode, or a finger held still LONG_MS first). Two fingers pinch: zoom
  // about their midpoint and pan with it. A double tap fits and resets the window.
  const pts = new Map();          // pointerId -> { x, y } (client px)
  let drag = null;                // one-pointer gesture
  let pinch = null;               // two-finger gesture
  let touchWindow = false;        // the W/L toggle: one finger windows instead of panning
  let press = 0;                  // the long-press timer
  let lastTap = null;             // { t, x, y } of the last short touch
  const LONG_MS = 450, SLOP = 8, TAP_MS = 300;

  const local = (x, y) => {
    const r = canvas.getBoundingClientRect();
    return [(x - r.left) * dpr(), (y - r.top) * dpr()];
  };
  const setMode = (mode) => { drag.mode = mode; canvas.classList.toggle('windowing', mode === 'window'); };
  const startDrag = (p, ev, mode) => {
    drag = { x: p.x, y: p.y, x0: p.x, y0: p.y, t0: performance.now(), moved: false, touch: ev.pointerType === 'touch',
      mode, view: { ...view }, win: { ...win } };
    canvas.classList.toggle('windowing', mode === 'window');
  };
  const startPinch = () => {
    const [a, b] = [...pts.values()];
    const [mx, my] = local((a.x + b.x) / 2, (a.y + b.y) / 2);
    pinch = { d: Math.hypot(a.x - b.x, a.y - b.y) || 1, mx, my, view: { ...view } };
  };
  const zoomAt = (px, py, s) => {
    s = Math.min(16, Math.max(0.02, s));
    view = { s, x: px - (px - view.x) * (s / view.s), y: py - (py - view.y) * (s / view.s) };
  };

  canvas.addEventListener('contextmenu', (ev) => ev.preventDefault());
  canvas.addEventListener('pointerdown', (ev) => {
    if (!img) return;
    canvas.setPointerCapture(ev.pointerId);
    pts.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
    clearTimeout(press);
    if (pts.size === 2) { drag = null; startPinch(); canvas.classList.remove('windowing'); return; }
    if (pts.size > 2) return;
    const windowing = ev.button === 2 || ev.shiftKey || (ev.pointerType === 'touch' && touchWindow);
    startDrag(pts.get(ev.pointerId), ev, windowing ? 'window' : 'pan');
    if (drag.touch && !windowing) {
      press = setTimeout(() => {  // held still: this drag windows
        if (drag && !drag.moved && pts.size === 1) {
          drag.x = drag.x0; drag.y = drag.y0; drag.view = { ...view }; drag.win = { ...win };
          setMode('window');
          navigator.vibrate?.(15);
        }
      }, LONG_MS);
    }
  });
  canvas.addEventListener('pointermove', (ev) => {
    const p = pts.get(ev.pointerId);
    if (!p) return;
    p.x = ev.clientX; p.y = ev.clientY;
    if (pinch && pts.size >= 2) {
      const [a, b] = [...pts.values()];
      const d = Math.hypot(a.x - b.x, a.y - b.y) || 1;
      const [mx, my] = local((a.x + b.x) / 2, (a.y + b.y) / 2);
      const s = Math.min(16, Math.max(0.02, pinch.view.s * (d / pinch.d)));
      // the image point under the first midpoint follows the fingers' midpoint
      const ix = (pinch.mx - pinch.view.x) / pinch.view.s, iy = (pinch.my - pinch.view.y) / pinch.view.s;
      view = { s, x: mx - ix * s, y: my - iy * s };
      redraw();
      return;
    }
    if (!drag) return;
    const dx = p.x - drag.x, dy = p.y - drag.y;
    if (!drag.moved && Math.hypot(p.x - drag.x0, p.y - drag.y0) > SLOP) { drag.moved = true; clearTimeout(press); }
    if (drag.mode === 'pan') {
      view = { ...drag.view, x: drag.view.x + dx * dpr(), y: drag.view.y + dy * dpr() };
    } else {
      const k = drag.touch ? 2 : 1;  // a finger travels less than a mouse
      win = { w: Math.min(2 * FULL, Math.max(256, drag.win.w * Math.exp((dx * k) / 200))),
        c: Math.min(FULL, Math.max(0, drag.win.c - dy * k * 150)) };
      lutDirty = true;
    }
    redraw();
  });
  const end = (ev) => {
    const had = pts.size;
    pts.delete(ev.pointerId);
    clearTimeout(press);
    if (had === 2 && pts.size === 1) {  // one finger lifted from a pinch: the other pans on
      pinch = null;
      const [id, q] = [...pts.entries()][0];
      startDrag(q, { pointerType: 'touch', pointerId: id }, 'pan');
      drag.moved = true;  // not a tap
      return;
    }
    if (pts.size >= 2) { startPinch(); return; }
    if (pts.size === 0) {
      if (drag?.touch && !drag.moved && ev.type === 'pointerup' && performance.now() - drag.t0 < TAP_MS) {
        const now = performance.now();
        if (lastTap && now - lastTap.t < TAP_MS + 100 && Math.hypot(drag.x0 - lastTap.x, drag.y0 - lastTap.y) < 30) {
          resetWindow(); fit(); lastTap = null;
        } else lastTap = { t: now, x: drag.x0, y: drag.y0 };
      }
      drag = null; pinch = null;
      canvas.classList.remove('windowing');
    }
  };
  canvas.addEventListener('pointerup', end);
  canvas.addEventListener('pointercancel', end);
  canvas.addEventListener('dblclick', () => { resetWindow(); fit(); });  // after a double tap too: the same
  new ResizeObserver(() => redraw()).observe(wrap);

  return {
    el: wrap,
    /** Show an image ({ rows, cols, data: Uint16Array }), fitted, window reset; null clears. */
    show(image) {
      img = image;
      if (img) { off.width = img.cols; off.height = img.rows; }
      win = { c: FULL / 2, w: FULL };
      lutDirty = true;
      readout.textContent = '';
      fit();
      redraw();
    },
    fit, actual, resetWindow,
    /** Touch: one finger windows (true) or pans (false). */
    setTouchWindow(on) { touchWindow = !!on; },
  };
}
