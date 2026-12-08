import * as pdfjsLib from './vendor/pdfjs/pdf.min.mjs'; // pdf.js 4.10.38, bundled for offline use
pdfjsLib.GlobalWorkerOptions.workerSrc = './vendor/pdfjs/pdf.worker.min.mjs';
import { isSubfigureAlt, markerOf, markerScheme, markerAt, parseBatch, planBatch } from './batch.js';

const $ = (id) => document.getElementById(id);
const CANDIDATE_KINDS = new Set(['image', 'form', 'shading']);
const ZOOMS = [0.5, 0.75, 1, 1.25, 1.5, 2, 2.5, 3];

const S = {
  docId: null, name: '', bytes: null, pdf: null,
  zoom: 1.25, mode: 'select', pages: [], figures: [], selected: null,
  filter: 'all', dirty: false, nextKey: 1, scanned: 0,
};

// ------------------------------------------------------------------ helpers
function toast(msg, isError = false) {
  const t = $('toast');
  t.textContent = msg;
  t.className = 'toast show' + (isError ? ' error' : '');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.className = 'toast'), isError ? 5000 : 2600);
}
function busy(on, text = 'Working…') { $('busy').hidden = !on; $('busyText').textContent = text; }
const union = (a, b) => (!a ? b : !b ? a : [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[2], b[2]), Math.max(a[3], b[3])]);
const area = (b) => Math.max(0, b[2] - b[0]) * Math.max(0, b[3] - b[1]);
function interArea(a, b) {
  const w = Math.min(a[2], b[2]) - Math.max(a[0], b[0]);
  const h = Math.min(a[3], b[3]) - Math.max(a[1], b[1]);
  return w > 0 && h > 0 ? w * h : 0;
}
const status = (f) => (f.decorative ? 'deco' : f.alt.trim() ? 'ok' : 'missing');

async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).error || msg; } catch { /* not json */ }
    throw new Error(msg);
  }
  return res;
}

// ------------------------------------------------------------------ opening
async function openBytes(buf, name, keepView = false) {
  busy(true, 'Opening ' + name + '…');
  const prevScroll = $('viewer').scrollTop;
  try {
    const info = await (await api('api/open', { method: 'POST', body: buf })).json();
    const pdf = await pdfjsLib.getDocument({ data: new Uint8Array(buf.slice(0)) }).promise;
    if (S.pdf) S.pdf.destroy();
    Object.assign(S, { docId: info.docId, name, bytes: buf, pdf, pages: [], figures: [], selected: null, dirty: false, scanned: 0, captionsDone: false });

    $('docTitle').value = info.title || '';
    // Checkers require a document language; suggest the browser's if the file has none.
    $('docLang').value = info.lang || navigator.language || 'en-US';
    $('fileName').textContent = name + (info.tagged ? ' · tagged' : ' · untagged');
    $('empty').hidden = true;
    for (const id of ['docPanel', 'summaryPanel', 'listPanel']) $(id).hidden = false;
    $('editor').hidden = true;
    $('save').disabled = false;
    $('batchOpen').disabled = false;

    const container = $('pages');
    container.innerHTML = '';
    for (let i = 0; i < pdf.numPages; i++) {
      const pdfPage = await pdf.getPage(i + 1);
      const el = document.createElement('div');
      el.className = 'page';
      el.innerHTML = `<span class="pageno">Page ${i + 1}</span><canvas></canvas><div class="overlay"></div>`;
      container.appendChild(el);
      const p = { index: i, pdfPage, el, canvas: el.querySelector('canvas'), overlay: el.querySelector('.overlay'),
        viewport: null, rendered: false, renderTask: null, analysis: null, analysisP: null };
      S.pages.push(p);
      bindOverlay(p);
    }
    for (const [seq, f] of info.figures.entries()) {
      S.figures.push({ key: S.nextKey++, seq, source: 'existing', page: f.page, mcids: f.mcids, structId: f.structId,
        alt: f.alt, origAlt: f.alt, repaired: !!f.repaired, decorative: false, bbox: null, items: [] });
    }
    layout();
    if (keepView) $('viewer').scrollTop = prevScroll;
    renderVisible();
    refreshAll();
    scanAllPages();
  } catch (e) {
    console.error(e);
    toast('Could not open file: ' + e.message, true);
  } finally {
    busy(false);
  }
}

async function scanAllPages() {
  const docId = S.docId;
  for (const p of S.pages) {
    if (S.docId !== docId) return;
    await ensureAnalysis(p);
    await ensureCaptions(p);
  }
  if (S.docId !== docId) return;
  S.captionsDone = true;
  refreshAll(); // caption numbers may relabel figures
  if ($('batchDlg').open) renderBatch();
}

// ------------------------------------------------------------------ captions
// "Figure 4:" / "Fig. 4." lines in the page text, used to number figures the
// way the document does and to tell which images belong to which figure.
const CAPTION_RE = /^\s*(?:figure|fig\.?)\s*(\d+)\s*[:.]/i;

async function ensureCaptions(p) {
  if (p.captions) return p.captions;
  const caps = [];
  try {
    const tc = await p.pdfPage.getTextContent();
    const lines = [];
    for (const it of tc.items) {
      if (!it.str || !it.str.trim()) continue;
      const x = it.transform[4], y = it.transform[5], h = it.height || Math.abs(it.transform[3]);
      let line = lines.find((l) => Math.abs(l.y - y) < 2 && x >= l.x1 - 2 && x - l.x1 < 30);
      if (!line) { line = { y, x0: x, x1: x, top: y + h, parts: [] }; lines.push(line); }
      line.parts.push(it.str);
      line.x1 = x + (it.width || 0);
      line.top = Math.max(line.top, y + h);
    }
    for (const l of lines) {
      // Try from each piece so margin line numbers ("284 Fig. 2.") don't hide a caption.
      for (let k = 0; k < l.parts.length; k++) {
        const m = l.parts.slice(k).join('').match(CAPTION_RE);
        if (m) { caps.push({ num: +m[1], top: l.top, y: l.y, x: l.x0 }); break; }
      }
    }
  } catch (e) { console.warn('caption scan failed', e); }
  p.captions = caps;
  return caps;
}

/** Number of the caption just below a box on its page (captions sit under figures). */
function captionFor(pageIndex, bbox) {
  const caps = S.pages[pageIndex]?.captions;
  if (!caps || !bbox) return null;
  let best = null;
  for (const c of caps) if (c.top <= bbox[1] + 12 && (!best || c.top > best.top)) best = c;
  return best ? best.num : null;
}

/** Untagged images grouped by the figure caption below them, in reading order. */
function untaggedByCaption() {
  const map = new Map();
  for (const p of S.pages) {
    if (!p.analysis || !p.captions) continue;
    for (const it of candidates(p)) {
      if (Math.min(it.bbox[2] - it.bbox[0], it.bbox[3] - it.bbox[1]) < 24) continue; // icons, rules
      const num = captionFor(p.index, it.bbox);
      if (num == null) continue;
      if (!map.has(num)) map.set(num, { page: p.index, images: [] });
      const g = map.get(num);
      if (g.page === p.index) g.images.push({ id: it.id, bbox: it.bbox });
    }
  }
  for (const g of map.values()) g.images = readingOrder(g.images);
  return map;
}

/** Order boxes like a reader: rows top to bottom, each row left to right.
 *  Boxes share a row when their vertical extents mostly overlap, so a taller
 *  panel next to a shorter one (different tops, same row) stays in place. */
function readingOrder(images) {
  const rows = [];
  for (const im of [...images].sort((a, b) => b.bbox[3] - a.bbox[3])) {
    const [, y0, , y1] = im.bbox;
    const row = rows.find((r) => {
      const overlap = Math.min(r.y1, y1) - Math.max(r.y0, y0);
      return overlap > 0.5 * Math.min(r.y1 - r.y0, y1 - y0);
    });
    if (row) { row.items.push(im); row.y0 = Math.min(row.y0, y0); row.y1 = Math.max(row.y1, y1); }
    else rows.push({ y0, y1, items: [im] });
  }
  rows.sort((a, b) => b.y1 - a.y1);
  return rows.flatMap((r) => r.items.sort((a, b) => a.bbox[0] - b.bbox[0]));
}

function ensureAnalysis(p) {
  if (p.analysis) return Promise.resolve(p.analysis);
  if (!p.analysisP) {
    const docId = S.docId;
    p.analysisP = api(`api/page/${docId}/${p.index}`).then((r) => r.json()).then((a) => {
      if (S.docId !== docId) return a;
      a.items = a.items.map(([id, kind, x0, y0, x1, y1, locked, mcid]) =>
        ({ id, kind, bbox: [x0, y0, x1, y1], locked: !!locked, mcid }));
      a.byId = new Map(a.items.map((it) => [it.id, it]));
      p.analysis = a;
      S.scanned++;
      for (const f of S.figures) {
        if (f.source === 'existing' && f.page === p.index && !f.bbox) {
          for (const m of f.mcids) f.bbox = union(f.bbox, a.mcidBoxes[m]);
        }
      }
      drawOverlay(p);
      refreshAll(false);
      return a;
    }).catch((e) => { p.analysisP = null; toast('Page analysis failed: ' + e.message, true); });
  }
  return p.analysisP;
}

// ------------------------------------------------------------------ rendering
function layout() {
  for (const p of S.pages) {
    p.viewport = p.pdfPage.getViewport({ scale: S.zoom });
    const { width, height } = p.viewport;
    p.el.style.width = width + 'px';
    p.el.style.height = height + 'px';
    p.canvas.style.width = width + 'px';
    p.canvas.style.height = height + 'px';
    p.rendered = false;
    drawOverlay(p);
  }
  $('zoomLabel').textContent = Math.round(S.zoom * 100) + '%';
}

function renderPage(p) {
  if (p.rendered) return Promise.resolve();
  if (p.renderTask) return p.renderTask.promise.catch(() => {});
  const dpr = window.devicePixelRatio || 1;
  const vp = p.viewport;
  p.canvas.width = Math.floor(vp.width * dpr);
  p.canvas.height = Math.floor(vp.height * dpr);
  const task = p.pdfPage.render({
    canvasContext: p.canvas.getContext('2d'), viewport: vp,
    transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : null,
  });
  p.renderTask = task;
  return task.promise.then(() => { p.rendered = true; }).catch(() => {}).finally(() => { p.renderTask = null; });
}

function renderVisible() {
  const v = $('viewer').getBoundingClientRect();
  for (const p of S.pages) {
    const r = p.el.getBoundingClientRect();
    if (r.bottom > v.top - 600 && r.top < v.bottom + 600) {
      renderPage(p);
      ensureAnalysis(p);
    }
  }
}

/** PDF user-space bbox -> CSS pixel rect inside the page element. */
function toRect(p, b) {
  const [x1, y1, x2, y2] = p.viewport.convertToViewportRectangle(b);
  let left = Math.min(x1, x2), top = Math.min(y1, y2), w = Math.abs(x2 - x1), h = Math.abs(y2 - y1);
  if (w < 6) { left -= (6 - w) / 2; w = 6; }
  if (h < 6) { top -= (6 - h) / 2; h = 6; }
  return { left, top, width: w, height: h };
}
function place(el, r) {
  el.style.left = r.left + 'px'; el.style.top = r.top + 'px';
  el.style.width = r.width + 'px'; el.style.height = r.height + 'px';
}

function usedItems(pageIndex) {
  const used = new Set();
  for (const f of S.figures) if (f.page === pageIndex) for (const id of f.items) used.add(id);
  return used;
}

function candidates(p) {
  if (!p.analysis) return [];
  const used = usedItems(p.index);
  const pageArea = area(p.analysis.box);
  return p.analysis.items.filter((it) => CANDIDATE_KINDS.has(it.kind) && !it.locked && !used.has(it.id)
    && it.bbox[2] - it.bbox[0] > 4 && it.bbox[3] - it.bbox[1] > 4 && area(it.bbox) < 0.95 * pageArea);
}

function drawOverlay(p) {
  const ov = p.overlay;
  ov.innerHTML = '';
  ov.classList.toggle('draw', S.mode === 'draw');
  if (!p.viewport) return;
  for (const it of candidates(p)) {
    const d = document.createElement('div');
    d.className = 'box cand';
    d.dataset.item = it.id;
    d.title = `Untagged ${it.kind}: click to tag as a figure`;
    place(d, toRect(p, it.bbox));
    d.addEventListener('click', (e) => { e.stopPropagation(); if (S.mode === 'select') createFigure(p, [it.id]); });
    ov.appendChild(d);
  }
  for (const f of S.figures) {
    if (f.page !== p.index || !f.bbox) continue;
    const d = document.createElement('div');
    d.className = `box fig ${status(f)}` + (f === S.selected ? ' selected' : '');
    d.dataset.key = f.key;
    place(d, toRect(p, f.bbox));
    const st = status(f);
    d.innerHTML = `<span class="tag">${f.label}${st === 'deco' ? ' · decorative' : st === 'missing' ? ' · no alt' : ''}</span>`;
    d.title = f.decorative ? 'Decorative artifact' : f.alt || 'No alternate text';
    d.addEventListener('click', (e) => { e.stopPropagation(); if (S.mode === 'select') select(f); });
    ov.appendChild(d);
  }
}

// ------------------------------------------------------------------ draw-a-box
function bindOverlay(p) {
  const ov = p.overlay;
  let start = null, rectEl = null, captured = [];

  const local = (e) => {
    const r = ov.getBoundingClientRect();
    return [Math.max(0, Math.min(r.width, e.clientX - r.left)), Math.max(0, Math.min(r.height, e.clientY - r.top))];
  };
  const pdfRect = (a, b) => {
    const [x1, y1] = p.viewport.convertToPdfPoint(a[0], a[1]);
    const [x2, y2] = p.viewport.convertToPdfPoint(b[0], b[1]);
    return [Math.min(x1, x2), Math.min(y1, y2), Math.max(x1, x2), Math.max(y1, y2)];
  };
  const capture = (rect) => {
    if (!p.analysis) return [];
    const used = usedItems(p.index);
    return p.analysis.items.filter((it) => {
      if (it.locked || used.has(it.id)) return false;
      const a = area(it.bbox);
      if (a > 1) return interArea(it.bbox, rect) / a >= 0.6;
      const cx = (it.bbox[0] + it.bbox[2]) / 2, cy = (it.bbox[1] + it.bbox[3]) / 2;
      return cx >= rect[0] && cx <= rect[2] && cy >= rect[1] && cy <= rect[3];
    });
  };
  const clearCapture = () => ov.querySelectorAll('.capture').forEach((n) => n.remove());

  ov.addEventListener('pointerdown', (e) => {
    if (S.mode !== 'draw' || e.button !== 0) return;
    e.preventDefault();
    ensureAnalysis(p);
    start = local(e);
    rectEl = document.createElement('div');
    rectEl.className = 'dragrect';
    ov.appendChild(rectEl);
    ov.setPointerCapture(e.pointerId);
  });
  ov.addEventListener('pointermove', (e) => {
    if (!start) return;
    const cur = local(e);
    place(rectEl, { left: Math.min(start[0], cur[0]), top: Math.min(start[1], cur[1]),
      width: Math.abs(cur[0] - start[0]), height: Math.abs(cur[1] - start[1]) });
    captured = capture(pdfRect(start, cur));
    clearCapture();
    for (const it of captured) {
      const c = document.createElement('div');
      c.className = 'capture';
      place(c, toRect(p, it.bbox));
      ov.appendChild(c);
    }
  });
  const finish = (e) => {
    if (!start) return;
    const cur = local(e);
    const small = Math.abs(cur[0] - start[0]) < 5 && Math.abs(cur[1] - start[1]) < 5;
    captured = small ? [] : capture(pdfRect(start, cur));
    start = null;
    rectEl?.remove();
    clearCapture();
    if (small) return;
    if (!p.analysis) return toast('Still reading this page. Try again in a moment.');
    if (!captured.length) return toast('Nothing untagged inside that box.');
    createFigure(p, captured.map((it) => it.id));
  };
  ov.addEventListener('pointerup', finish);
  ov.addEventListener('pointercancel', () => { start = null; rectEl?.remove(); clearCapture(); });
  ov.addEventListener('click', (e) => { if (S.mode === 'select' && e.target === ov) select(null); });
}

// ------------------------------------------------------------------ figures
function createFigure(p, itemIds) {
  let bbox = null;
  for (const id of itemIds) bbox = union(bbox, p.analysis.byId.get(id).bbox);
  const f = { key: S.nextKey++, source: 'new', page: p.index, items: itemIds, bbox, alt: '', decorative: false };
  S.figures.push(f);
  S.dirty = true;
  select(f, { focus: true, scroll: false });
}

function removeFigure(f) {
  if (!f || f.source !== 'new') return;
  S.figures = S.figures.filter((x) => x !== f);
  if (S.selected === f) S.selected = null;
  S.dirty = true;
  refreshAll();
}

/** Within a page, existing tags keep the PDF's tag-tree order (so subfigures
 *  stay right after their parent); new figures follow, top to bottom. */
function ordered() {
  const byPage = new Map();
  for (const f of S.figures) {
    if (!byPage.has(f.page)) byPage.set(f.page, []);
    byPage.get(f.page).push(f);
  }
  const out = [];
  for (const page of [...byPage.keys()].sort((a, b) => a - b)) {
    const fs = byPage.get(page);
    out.push(
      ...fs.filter((f) => f.source === 'existing').sort((a, b) => a.seq - b.seq),
      ...readingOrder(fs.filter((f) => f.source !== 'existing' && f.bbox)),
      ...fs.filter((f) => f.source !== 'existing' && !f.bbox),
    );
  }
  return out;
}

/** Number figures and nest subfigures. A figure whose alt text starts with
 *  "Subfigure" (or "Panel", or a marker like "(b)") belongs to the previous main
 *  figure on the same page; "(a)" starts a new group. Every member of a group is
 *  labelled in the style its alt text uses: Figure 4 (a), (b) / (i), (ii) / …
 *  Also records S.groups for batch matching.                                    */
function assignLabels() {
  const groups = [];
  for (const f of ordered()) {
    const g = groups[groups.length - 1];
    if (g && g.parent.page === f.page && !f.decorative && isSubfigureAlt(f.alt)) g.children.push(f);
    else groups.push({ parent: f, children: [] });
  }
  // Use the document's own "Figure N" caption numbers when the captioned
  // groups have distinct ones. Images without a caption (a license logo, an
  // author photo) are then plain "Image" and don't shift the numbering.
  // With no usable captions, count figures in order.
  const capNums = groups.map((g) => {
    let box = null;
    for (const f of [g.parent, ...g.children]) box = union(box, f.bbox);
    return captionFor(g.parent.page, box);
  });
  const captioned = capNums.filter((c) => c != null);
  const useCaptions = captioned.length > 0 && new Set(captioned).size === captioned.length;
  S.groups = groups.map((g, i) => {
    const n = useCaptions ? capNums[i] : i + 1;
    const name = n == null ? 'Image' : `Figure ${n}`;
    Object.assign(g.parent, { parent: null, figNum: n, marker: null, label: name });
    if (g.children.length) {
      const markers = g.children.map((c) => markerOf(c.alt));
      const scheme = markerScheme(markers.filter(Boolean));
      g.parent.marker = markerAt(scheme, 1);
      g.parent.label = `${name} (${g.parent.marker})`;
      g.children.forEach((c, j) => {
        const marker = markers[j] ?? markerAt(scheme, j + 2);
        Object.assign(c, { parent: g.parent, figNum: n, marker, label: `${name} (${marker})` });
      });
    }
    return { n, members: [g.parent, ...g.children] };
  });
}

function select(f, { focus = false, scroll = true } = {}) {
  S.selected = f;
  refreshAll();
  const ed = $('editor');
  if (!f) { ed.hidden = true; return; }
  ed.hidden = false;
  $('edTitle').textContent = `${f.label} · page ${f.page + 1}` + (f.source === 'existing' ? ' · existing tag' : ' · new');
  $('edAlt').value = f.alt;
  $('edAlt').disabled = f.decorative;
  $('edDecorative').checked = f.decorative;
  $('edDecorative').disabled = f.source === 'existing';
  $('edDecorative').parentElement.title = f.source === 'existing'
    ? 'Changing an existing tag to decorative is not supported yet.' : '';
  $('edRemove').hidden = f.source !== 'new';
  updateHint();
  drawPreview(f);
  if (scroll) scrollToFigure(f);
  if (focus && !f.decorative) $('edAlt').focus({ preventScroll: true });
}

async function scrollToFigure(f) {
  const p = S.pages[f.page];
  await ensureAnalysis(p);
  const v = $('viewer');
  const vr = v.getBoundingClientRect();
  const pr = p.el.getBoundingClientRect();
  let top = pr.top, bottom = pr.bottom;
  if (f.bbox) { const r = toRect(p, f.bbox); top = pr.top + r.top; bottom = top + r.height; }
  if (top < vr.top + 30 || bottom > vr.bottom - 30) {
    v.scrollTop += top - vr.top - Math.max(40, (vr.height - (bottom - top)) / 3);
  }
  renderVisible();
}

async function drawPreview(f) {
  const cv = $('edPreview');
  const ctx = cv.getContext('2d');
  const p = S.pages[f.page];
  await ensureAnalysis(p);
  await renderPage(p);
  if (S.selected !== f) return;
  ctx.clearRect(0, 0, cv.width, cv.height);
  if (!f.bbox || !p.rendered) { cv.hidden = true; return; }
  cv.hidden = false;
  const dpr = window.devicePixelRatio || 1;
  const r = toRect(p, f.bbox);
  const pad = 6;
  const sx = Math.max(0, (r.left - pad) * dpr), sy = Math.max(0, (r.top - pad) * dpr);
  const sw = Math.min(p.canvas.width - sx, (r.width + 2 * pad) * dpr);
  const sh = Math.min(p.canvas.height - sy, (r.height + 2 * pad) * dpr);
  const W = 600, H = 360;
  const k = Math.min(W / sw, H / sh, 2);
  cv.width = Math.max(1, Math.round(sw * k));
  cv.height = Math.max(1, Math.round(sh * k));
  cv.getContext('2d').drawImage(p.canvas, sx, sy, sw, sh, 0, 0, cv.width, cv.height);
}

function updateHint() {
  const f = S.selected;
  if (!f) return;
  const t = $('edAlt').value.trim();
  $('edCount').textContent = t.length;
  let w = '';
  if (/^(an? )?(image|picture|photo|graphic|figure) of\b/i.test(t)) w = '· Screen readers already say "graphic"; skip "image of".';  $('edWarn').textContent = w;
}

function nextMissing(after = S.selected) {
  const list = ordered().filter((f) => status(f) === 'missing');
  if (!list.length) return null;
  const all = ordered();
  const pos = after ? all.indexOf(after) : -1;
  return list.find((f) => all.indexOf(f) > pos) || list[0];
}

async function gotoNextUntagged() {
  const start = S.selected ? S.selected.page : 0;
  for (let k = 0; k < S.pages.length; k++) {
    const p = S.pages[(start + k) % S.pages.length];
    await ensureAnalysis(p);
    const c = candidates(p).sort((a, b) => b.bbox[3] - a.bbox[3]);
    if (c.length) {
      const v = $('viewer');
      const r = toRect(p, c[0].bbox);
      v.scrollTop += p.el.getBoundingClientRect().top + r.top - v.getBoundingClientRect().top - 120;
      renderVisible();
      if (S.mode !== 'select') setMode('select');
      const el = p.overlay.querySelector(`[data-item="${c[0].id}"]`);
      el?.animate([{ background: 'rgba(35,87,214,.45)' }, { background: 'rgba(35,87,214,.04)' }], { duration: 900, iterations: 2 });
      toast('Untagged image on page ' + (p.index + 1) + '. Click it to tag it.');
      return;
    }
  }
  toast('No untagged images detected.');
}

// ------------------------------------------------------------------ lists & summary
function refreshAll(overlays = true) {
  assignLabels();
  if (overlays) S.pages.forEach(drawOverlay);
  renderList();
  renderSummary();
}

function renderList() {
  const ul = $('figList');
  ul.innerHTML = '';
  assignLabels(); // alt text edits can turn a figure into a subfigure or back
  const list = ordered().filter((f) => S.filter === 'all' || status(f) === 'missing');
  if (!list.length) {
    ul.innerHTML = `<li class="empty-list">${S.figures.length ? 'Every figure has alternate text.' : 'No figures yet. Click an outlined image, or press B and draw a box.'}</li>`;
    return;
  }
  for (const f of list) {
    const st = status(f);
    const li = document.createElement('li');
    li.className = st + (f === S.selected ? ' selected' : '') + (f.parent && S.filter === 'all' ? ' sub' : '');
    const altText = st === 'deco' ? 'Decorative (artifact)' : st === 'ok' ? f.alt : 'No alternate text';
    li.innerHTML = `<span class="dot"></span><div><div class="name">${f.label}</div><div class="alt"></div></div>
      <span class="meta">${f.source === 'new' ? 'new' : f.alt !== f.origAlt ? 'edited' : f.repaired ? 'fixed encoding' : ''}</span>`;
    li.querySelector('.alt').textContent = altText;
    li.addEventListener('click', () => select(f));
    ul.appendChild(li);
  }
}

function renderSummary() {
  const n = S.figures.length;
  const ok = S.figures.filter((f) => status(f) === 'ok').length;
  const deco = S.figures.filter((f) => status(f) === 'deco').length;
  const missing = n - ok - deco;
  let untagged = 0;
  for (const p of S.pages) untagged += candidates(p).length;
  const scanning = S.scanned < S.pages.length ? ` (scanning ${S.scanned}/${S.pages.length} pages)` : '';
  $('summary').innerHTML =
    `<b>${n}</b> figure${n === 1 ? '' : 's'}: <b>${ok}</b> with alt text, <b>${deco}</b> decorative, ` +
    `<b class="${missing ? 'missing' : ''}">${missing}</b> missing alt.<br>` +
    `<b>${untagged}</b> detected image${untagged === 1 ? '' : 's'} not yet tagged${scanning}.`;
  $('progressBar').style.width = (n + untagged ? ((ok + deco) / (n + untagged)) * 100 : 0) + '%';
  $('nextUntagged').disabled = untagged === 0 && !scanning;
  $('nextMissing').disabled = missing === 0;
}

// ------------------------------------------------------------------ saving
async function save() {
  if (!S.docId) return;
  const missing = S.figures.filter((f) => status(f) === 'missing').length;
  if (missing && !confirm(`${missing} figure(s) have no alternate text. Accessibility checkers will flag them. Save anyway?`)) return;
  if (!$('docTitle').value.trim()) toast('Tip: give the document a title; checkers require one.');

  const payload = {
    docId: S.docId,
    title: $('docTitle').value,
    lang: $('docLang').value,
    // In reading order: the server adds tags to the tree in this order.
    newFigures: ordered().filter((f) => f.source === 'new').map((f) => ({
      page: f.page, itemIds: f.items, alt: f.alt, decorative: f.decorative, bbox: f.bbox })),
    existingEdits: S.figures.filter((f) => f.source === 'existing' && (f.alt !== f.origAlt || f.repaired))
      .map((f) => ({ structId: f.structId, alt: f.alt })),
  };
  const base = S.name.replace(/\.pdf$/i, '');
  const outName = /_tagged$/i.test(base) ? base + '.pdf' : base + '_tagged.pdf';

  // Ask for the destination first (the picker must open straight from the click).
  let handle = null;
  if (window.showSaveFilePicker) {
    try {
      handle = await window.showSaveFilePicker({ suggestedName: outName,
        types: [{ description: 'PDF', accept: { 'application/pdf': ['.pdf'] } }] });
    } catch (e) {
      if (e.name === 'AbortError') return;
      handle = null;
    }
  }
  busy(true, 'Writing tags…');
  let buf;
  try {
    const res = await api('api/save', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
    buf = await res.arrayBuffer();
    if (handle) {
      const w = await handle.createWritable();
      await w.write(buf);
      await w.close();
    } else {
      const a = document.createElement('a');
      a.href = URL.createObjectURL(new Blob([buf], { type: 'application/pdf' }));
      a.download = outName;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 10000);
    }
  } catch (e) {
    busy(false);
    return toast('Save failed: ' + e.message, true);
  }
  busy(false);
  const savedAs = handle ? handle.name : outName;
  await openBytes(buf, savedAs, true);   // continue editing the tagged file
  toast(`Saved ${savedAs}`);
}

// ------------------------------------------------------------------ wiring
function setMode(m) {
  S.mode = m;
  $('modeSelect').classList.toggle('active', m === 'select');
  $('modeDraw').classList.toggle('active', m === 'draw');
  S.pages.forEach((p) => p.overlay.classList.toggle('draw', m === 'draw'));
}

function setZoom(z) {
  const v = $('viewer');
  const ratio = v.scrollTop / Math.max(1, v.scrollHeight);
  S.zoom = z;
  S.pages.forEach((p) => p.renderTask?.cancel());
  layout();
  v.scrollTop = ratio * v.scrollHeight;
  renderVisible();
  if (S.selected) drawPreview(S.selected);
}

function openFile(file) {
  if (!file) return;
  if (S.dirty && !confirm('Discard unsaved tags?')) return;
  file.arrayBuffer().then((buf) => openBytes(buf, file.name));
}

$('file').addEventListener('change', (e) => { openFile(e.target.files[0]); e.target.value = ''; });
$('modeSelect').addEventListener('click', () => setMode('select'));
$('modeDraw').addEventListener('click', () => setMode('draw'));
$('zoomIn').addEventListener('click', () => setZoom(ZOOMS.find((z) => z > S.zoom) ?? S.zoom));
$('zoomOut').addEventListener('click', () => setZoom([...ZOOMS].reverse().find((z) => z < S.zoom) ?? S.zoom));
$('save').addEventListener('click', save);
$('viewer').addEventListener('scroll', () => { cancelAnimationFrame(renderVisible._r); renderVisible._r = requestAnimationFrame(renderVisible); });
window.addEventListener('resize', renderVisible);
$('fltAll').addEventListener('click', () => { S.filter = 'all'; $('fltAll').classList.add('active'); $('fltMissing').classList.remove('active'); renderList(); });
$('fltMissing').addEventListener('click', () => { S.filter = 'missing'; $('fltMissing').classList.add('active'); $('fltAll').classList.remove('active'); renderList(); });
$('nextMissing').addEventListener('click', () => { const f = nextMissing(); if (f) select(f, { focus: true }); });
$('nextUntagged').addEventListener('click', gotoNextUntagged);
for (const id of ['docTitle', 'docLang']) $(id).addEventListener('input', () => (S.dirty = true));

$('edAlt').addEventListener('input', () => {
  const f = S.selected;
  if (!f) return;
  f.alt = $('edAlt').value;
  S.dirty = true;
  updateHint();
  const el = S.pages[f.page].overlay.querySelector(`[data-key="${f.key}"]`);
  if (el) {
    const st = status(f);
    el.className = `box fig ${st} selected`;
    el.querySelector('.tag').textContent = `${f.label}${st === 'missing' ? ' · no alt' : ''}`;
  }
  renderList();
  renderSummary();
});
$('edDecorative').addEventListener('change', () => {
  const f = S.selected;
  if (!f) return;
  f.decorative = $('edDecorative').checked;
  $('edAlt').disabled = f.decorative;
  S.dirty = true;
  refreshAll();
});
$('edRemove').addEventListener('click', () => removeFigure(S.selected));
$('edNext').addEventListener('click', advance);

function advance() {
  const f = nextMissing();
  if (f && f !== S.selected) select(f, { focus: true });
  else if (!f) { select(null); toast('All figures have alternate text.'); }
  else toast('This figure still needs alternate text.');
}

// ------------------------------------------------------------------ batch alt text
const STATUS_TEXT = {
  fill: 'Adds alt text', replace: 'Replaces existing', same: 'Unchanged',
  deco: 'Decorative: skipped', missing: 'Not found', overridden: 'Overridden below',
  tag: 'Tags image as new figure', skip: 'Skipped',
};
const batchOff = new Set(); // labels the user unticked
let batchRows = [];

function renderBatch() {
  assignLabels();
  batchRows = planBatch(parseBatch($('batchText').value), S.groups, untaggedByCaption());
  const tb = $('batchRows');
  tb.innerHTML = '';
  if (!batchRows.length) {
    tb.innerHTML = `<tr class="empty-rows"><td colspan="4">${$('batchText').value.trim()
      ? 'No lines starting with "Figure N" were found.' : 'A preview of each figure\'s new alt text appears here.'}</td></tr>`;
  }
  for (const r of batchRows) {
    r.usable = r.status === 'fill' || r.status === 'replace' || r.status === 'tag';
    const tr = document.createElement('tr');
    tr.innerHTML = `<td><input type="checkbox"></td><td></td><td class="alt"><div class="txt"></div><div class="note"></div></td>
      <td><span class="chip ${r.status}">${STATUS_TEXT[r.status]}</span></td>`;
    const cb = tr.querySelector('input');
    cb.disabled = !r.usable;
    cb.checked = r.usable && !batchOff.has(r.label);
    cb.setAttribute('aria-label', `Apply to ${r.label}`);
    cb.addEventListener('change', () => { cb.checked ? batchOff.delete(r.label) : batchOff.add(r.label); updateBatchSummary(); });
    r.cb = cb;
    tr.children[1].textContent = r.label;
    tr.querySelector('.txt').textContent = r.text;
    tr.querySelector('.note').textContent = r.note || (r.status === 'replace' ? 'Was: ' + r.fig.alt.trim() : '');
    tb.appendChild(tr);
  }
  updateBatchSummary();
}

function updateBatchSummary() {
  const n = batchRows.filter((r) => r.cb?.checked).length;
  const missing = batchRows.filter((r) => r.status === 'missing').length;
  $('batchSummary').textContent = batchRows.length
    ? `${n} figure${n === 1 ? '' : 's'} will be updated` + (missing ? ` · ${missing} not matched` : '')
      + (!S.captionsDone ? ` · still reading pages (${S.scanned}/${S.pages.length}), preview will refresh` : '') : '';
  $('batchApply').disabled = n === 0;
  $('batchApply').textContent = n ? `Apply to ${n}` : 'Apply';
  const usable = batchRows.filter((r) => r.usable);
  $('batchAll').checked = usable.length > 0 && usable.every((r) => r.cb.checked);
}

$('batchOpen').addEventListener('click', () => { $('batchDlg').showModal(); renderBatch(); $('batchText').focus(); });
let batchTimer;
$('batchText').addEventListener('input', () => { clearTimeout(batchTimer); batchTimer = setTimeout(renderBatch, 200); });
$('batchAll').addEventListener('change', () => {
  for (const r of batchRows) if (r.usable) { r.cb.checked = $('batchAll').checked; r.cb.checked ? batchOff.delete(r.label) : batchOff.add(r.label); }
  updateBatchSummary();
});
$('batchApply').addEventListener('click', (e) => {
  e.preventDefault();
  const rows = batchRows.filter((r) => r.cb?.checked);
  for (const r of rows) {
    if (r.fig) r.fig.alt = r.text;
    else if (r.create) {
      S.figures.push({ key: S.nextKey++, source: 'new', page: r.create.page, items: r.create.itemIds,
        bbox: r.create.bbox, alt: r.text, decorative: false });
    }
  }
  if (!rows.length) return;
  S.dirty = true;
  $('batchDlg').close();
  refreshAll();
  if (S.selected) select(S.selected, { scroll: false });
  toast(`Updated alt text for ${rows.length} figure${rows.length === 1 ? '' : 's'}. Review, then save.`);
});
const batchTA = $('batchText');
batchTA.addEventListener('dragover', (e) => { e.preventDefault(); batchTA.classList.add('dragover'); });
batchTA.addEventListener('dragleave', () => batchTA.classList.remove('dragover'));
batchTA.addEventListener('drop', async (e) => {
  const file = [...e.dataTransfer.files][0];
  batchTA.classList.remove('dragover');
  if (!file) return; // plain dragged text: let the textarea handle it
  e.preventDefault();
  if (!/\.(txt|md|text|csv)$/i.test(file.name) && !file.type.startsWith('text/')) {
    return toast('Drop a plain-text file (.txt or .md). For Word, copy the text and paste it.', true);
  }
  batchTA.value = (batchTA.value.trim() ? batchTA.value + '\n\n' : '') + await file.text();
  renderBatch();
});

document.addEventListener('keydown', (e) => {
  if ($('batchDlg').open) return; // the dialog handles its own keys (Esc closes it)
  const inField = e.target.matches?.('textarea, input:not([type]), input[type=text], input[type=search]');
  const mod = e.ctrlKey || e.metaKey;
  if (mod && e.key.toLowerCase() === 's') { e.preventDefault(); save(); return; }
  if (mod && e.key.toLowerCase() === 'o') { e.preventDefault(); $('file').click(); return; }
  if (mod && e.key === 'Enter') { e.preventDefault(); advance(); return; }
  if (inField) { if (e.key === 'Escape') e.target.blur(); return; }
  if (mod || e.altKey) return;
  const k = e.key.toLowerCase();
  if (k === 'v') setMode('select');
  else if (k === 'b') setMode('draw');
  else if (k === 'n') { const f = nextMissing(); if (f) select(f, { focus: true }); }
  else if (k === 'delete' || k === 'backspace') removeFigure(S.selected);
  else if (k === 'escape') select(null);
  else if (k === '+' || k === '=') $('zoomIn').click();
  else if (k === '-') $('zoomOut').click();
});

const viewer = $('viewer');
viewer.addEventListener('dragover', (e) => { e.preventDefault(); viewer.classList.add('dragover'); });
viewer.addEventListener('dragleave', () => viewer.classList.remove('dragover'));
viewer.addEventListener('drop', (e) => {
  e.preventDefault();
  viewer.classList.remove('dragover');
  const file = [...e.dataTransfer.files].find((f) => /\.pdf$/i.test(f.name) || f.type === 'application/pdf');
  openFile(file);
});
window.addEventListener('beforeunload', (e) => { if (S.dirty) { e.preventDefault(); e.returnValue = ''; } });

// The web version (app.py) answers {web: true}; the desktop version (server.py) {web: false}.
const WEB = await fetch('api/info').then((r) => (r.ok ? r.json() : null))
  .then((j) => (j && j.web ? j : null)).catch(() => null);

if (WEB) {
  const note = document.createElement('p');
  note.className = 'webnote';
  note.innerHTML = `PDFs you open here are sent to this server to be tagged, up to ${WEB.maxMB} MB, `
    + `and deleted after ${WEB.ttlMinutes} minutes without use. For unpublished or sensitive documents, use the `
    + '<a href="https://github.com/WilliamGoss/alt-text-tagger/releases" target="_blank" rel="noopener">desktop version</a>, '
    + 'which keeps files on your computer.';
  $('empty').appendChild(note);
} else {
  // Keep-alive: the desktop app quits a while after its last tab closes.
  let serverGone = false;
  const TAB_ID = Math.random().toString(36).slice(2) + Date.now().toString(36);
  const ping = () => {
    fetch('api/ping', { method: 'POST', body: TAB_ID }).then(() => {
      if (serverGone) { serverGone = false; toast('Reconnected to Figure Tagger.'); }
    }).catch(() => {
      if (!serverGone) {
        serverGone = true;
        toast('Figure Tagger has stopped running. Start it again to keep working (unsaved tags are lost).', true);
      }
    });
  };
  ping();
  setInterval(ping, 20000);
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') ping(); });
  window.addEventListener('pagehide', (e) => { if (!e.persisted) navigator.sendBeacon('api/bye', TAB_ID); });
  // Restored from the back/forward cache: this tab is open again.
  window.addEventListener('pageshow', (e) => { if (e.persisted) ping(); });

  // testing hook: /?open=<url> loads a PDF served by this app
  const q = new URLSearchParams(location.search).get('open');
  if (q) fetch(q).then((r) => r.arrayBuffer()).then((b) => openBytes(b, q.split('/').pop()));
}
window.__tagger = S;
