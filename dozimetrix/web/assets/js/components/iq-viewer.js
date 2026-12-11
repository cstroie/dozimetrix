// A viewer for one grey image at full resolution (the reader's grading page): the image as the
// console displayed it (16-bit, GET /api/grading/images/{id}/pixels), drawn through a window/level
// look-up table, with zoom and pan.
//
//   wheel            zoom about the pointer
//   drag             pan
//   right-drag       window (left-right: width) / level (up-down: centre); also Shift+drag
//   double-click     fit, and the window reset
//
// The full-resolution image is kept windowed in an off-screen canvas; zoom and pan only redraw it.
import { h } from '../core/dom.js';

const FULL = 65536;

export function iqViewer() {
  const canvas = h('canvas', { class: 'iqv-canvas', 'aria-label': 'The image; drag to pan, wheel to zoom, right-drag to window' });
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

  let drag = null;
  canvas.addEventListener('contextmenu', (ev) => ev.preventDefault());
  canvas.addEventListener('pointerdown', (ev) => {
    if (!img) return;
    canvas.setPointerCapture(ev.pointerId);
    drag = { x: ev.clientX, y: ev.clientY, mode: ev.button === 2 || ev.shiftKey ? 'window' : 'pan', view: { ...view }, win: { ...win } };
    canvas.classList.toggle('windowing', drag.mode === 'window');
  });
  canvas.addEventListener('pointermove', (ev) => {
    if (!drag) return;
    const dx = ev.clientX - drag.x, dy = ev.clientY - drag.y;
    if (drag.mode === 'pan') {
      view = { ...drag.view, x: drag.view.x + dx * dpr(), y: drag.view.y + dy * dpr() };
    } else {
      win = { w: Math.min(2 * FULL, Math.max(256, drag.win.w * Math.exp(dx / 200))),
        c: Math.min(FULL, Math.max(0, drag.win.c - dy * 150)) };
      lutDirty = true;
    }
    redraw();
  });
  const end = () => { drag = null; canvas.classList.remove('windowing'); };
  canvas.addEventListener('pointerup', end);
  canvas.addEventListener('pointercancel', end);
  canvas.addEventListener('dblclick', () => { resetWindow(); fit(); });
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
  };
}
