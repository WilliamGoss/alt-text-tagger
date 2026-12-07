// Subfigure markers and batch alt-text parsing. Pure functions, no DOM.

const MARKER_SRC = String.raw`\(\s*([a-z]|[ivxlc]{1,6}|\d{1,2})\s*\)`;
export const MARKER = MARKER_SRC;

/** The first "(x)" marker near the start of a text, e.g. "b", "ii", "C", "2". */
export function markerOf(text) {
  const m = text.slice(0, 60).match(new RegExp(MARKER_SRC, 'i'));
  return m ? m[1] : null;
}

/** First member of a sequence: (a), (A), (i), (I), (1). */
export const isSequenceStart = (m) => /^(a|i|1)$/i.test(m);

/** Alt text that marks a figure as a later member of the group before it. */
export function isSubfigureAlt(alt) {
  if (!new RegExp(String.raw`^\s*(?:sub-?figures?|sub-?panels?|panels?\b|${MARKER_SRC})`, 'i').test(alt)) return false;
  const m = markerOf(alt);
  return !(m && isSequenceStart(m)); // "(a) …" starts a new figure group
}

/** Text that already starts with its own marker, e.g. "(b) …" or "Subfigure (b) …". */
const hasLeadingMarker = (t) =>
  new RegExp(String.raw`^\s*(?:(?:sub-?figures?|sub-?panels?|panels?)\s*)?${MARKER_SRC}`, 'i').test(t);

export function toRoman(n) {
  const t = [[100, 'c'], [90, 'xc'], [50, 'l'], [40, 'xl'], [10, 'x'], [9, 'ix'], [5, 'v'], [4, 'iv'], [1, 'i']];
  let s = '';
  for (const [v, r] of t) while (n >= v) { s += r; n -= v; }
  return s;
}
function fromRoman(s) {
  const v = { i: 1, v: 5, x: 10, l: 50, c: 100 };
  let n = 0;
  const t = s.toLowerCase();
  for (let i = 0; i < t.length; i++) n += v[t[i]] < (v[t[i + 1]] || 0) ? -v[t[i]] : v[t[i]];
  return n;
}

/** Numbering style of a group from its subfigures' markers. A lone "(i)" is
 *  ambiguous, so roman needs a multi-letter numeral (ii, iii, iv…). */
export function markerScheme(markers) {
  const upper = markers.length > 0 && /[A-Z]/.test(markers[0]) && markers[0] === markers[0].toUpperCase();
  if (markers.some((m) => /^\d+$/.test(m))) return { kind: 'num', upper };
  if (markers.some((m) => /^[ivxlc]{2,}$/i.test(m))) return { kind: 'roman', upper };
  return { kind: 'letter', upper };
}
/** k-th marker of a scheme (k = 1 for the first member). */
export function markerAt(scheme, k) {
  const s = scheme.kind === 'num' ? String(k) : scheme.kind === 'roman' ? toRoman(k) : String.fromCharCode(96 + k);
  return scheme.upper ? s.toUpperCase() : s;
}
/** Position of a marker within its scheme (1-based). */
function markerIndex(m, scheme) {
  if (/^\d+$/.test(m)) return +m;
  if (scheme.kind === 'roman' || /^[ivxlc]{2,}$/i.test(m)) return fromRoman(m);
  return m.toLowerCase().charCodeAt(0) - 96;
}

// ------------------------------------------------------------------ parsing

// "Figure 2:", "Fig. 2.", "Figure 2 (b):", "FIGURE 2 –", or "Figure 2" alone on a line.
const HEAD = new RegExp(String.raw`^\s*fig(?:ure|\.)?\s*(\d+)\s*(?:${MARKER_SRC})?\s*(?:[:.\-–—]\s*|$)`, 'i');
// Captions of things that are not figures ("Table 1: …") end the previous entry.
const OTHER_HEAD = /^\s*(tables?|tab\.|algorithms?|alg\.|listings?|equations?|eq\.|schemes?|exhibits?|plates?)\s*(\d+)\s*(?:[:.\-–—]\s*|$)/i;

const clean = (s) => s.replace(/\s+/g, ' ').trim();
/** Drop quotes wrapped around a whole description: “…” or "…". */
const unquote = (s) => {
  const m = s.match(/^[“"‘']([\s\S]*)[”"’']$/);
  return m ? m[1].trim() : s;
};

/** Split pasted text into entries: [{ num, marker|null, raw, body, line }] for
 *  figures and [{ skip: true, label, body }] for tables etc. Lines that don't
 *  start a new entry continue the previous one. */
export function parseBatch(text) {
  const entries = [];
  let cur = null;
  text.replace(/\r\n?/g, '\n').split('\n').forEach((line, i) => {
    let m = line.match(HEAD);
    if (m) {
      cur = { num: +m[1], marker: m[2] || null, raw: line.slice(m[0].length), line: i + 1 };
      entries.push(cur);
      return;
    }
    m = line.match(OTHER_HEAD);
    if (m) {
      const word = m[1].replace(/\.$/, '').replace(/s$/i, '');
      const name = { tab: 'Table', alg: 'Algorithm', eq: 'Equation' }[word.toLowerCase()] || word[0].toUpperCase() + word.slice(1).toLowerCase();
      cur = { skip: true, label: `${name} ${m[2]}`, raw: line.slice(m[0].length), line: i + 1 };
      entries.push(cur);
      return;
    }
    if (cur) cur.raw += '\n' + line;
  });
  for (const e of entries) {
    e.raw = unquote(e.raw.trim());
    e.body = clean(e.raw);
  }
  return entries.filter((e) => e.body);
}

/** Split "lead (a) one (b) two" into parts on a run of sequential markers.
 *  Markers written as "Subfigure (b)" or starting a line/sentence are trusted
 *  first, so a lead-in like "two subfigures, (a) and (b)," doesn't split.
 *  Out-of-sequence markers, e.g. "(i)…(iii)" inside part (a), stay in the text.
 *  Each part's text keeps its marker ("Subfigure (b) …" / "(b) …"). */
export function splitInline(raw) {
  const found = [...raw.matchAll(new RegExp(MARKER_SRC, 'gi'))].map((m) => {
    const before = raw.slice(0, m.index);
    const word = before.match(/(sub-?figure|sub-?panel|panel)\s*$/i);
    const strict = !!word || /(^|\n|[.;:!?]["”’)]?)\s*$/.test(before);
    return { marker: m[1], cut: word ? m.index - word[0].length : m.index, strict };
  });
  return splitRun(found.filter((f) => f.strict), raw) || splitRun(found, raw);
}

function splitRun(found, raw) {
  const startAt = found.findIndex((f) => isSequenceStart(f.marker));
  if (startAt < 0) return null;
  const first = found[startAt].marker;
  const scheme = /^\d$/.test(first) ? { kind: 'num', upper: false }
    : /^i$/i.test(first) ? { kind: 'roman', upper: first === 'I' }
      : { kind: 'letter', upper: first === 'A' };
  const cuts = [found[startAt]];
  for (const f of found.slice(startAt + 1)) {
    if (f.marker === markerAt(scheme, cuts.length + 1)) cuts.push(f);
  }
  if (cuts.length < 2) return null;
  const tidy = (s) => clean(s).replace(/(?:[\s;,]+and)?[\s;,]*$/i, '').trim();
  return {
    lead: tidy(raw.slice(0, cuts[0].cut)),
    parts: cuts.map((c, k) => ({ marker: c.marker, text: tidy(raw.slice(c.cut, k + 1 < cuts.length ? cuts[k + 1].cut : raw.length)) })),
  };
}

// ------------------------------------------------------------------ matching

const withMarker = (m, t) => (hasLeadingMarker(t) ? t : `(${m}) ${t}`);
const unionBox = (bs) => bs.reduce((a, b) => (!a ? b : [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[2], b[2]), Math.max(a[3], b[3])]), null);

/** Lead-in plus subfigure parts for one figure number, from "Figure N: (a) … (b) …"
 *  and/or "Figure N (b): …" entries. Explicit entries win over inline parts. */
function collectParts(plain, marked) {
  const plainRaw = plain.map((e) => e.raw).join('\n');
  const split = plainRaw.trim() ? splitInline(plainRaw) : null;
  const parts = split ? [...split.parts] : [];
  for (const e of marked) {
    const p = { marker: e.marker, text: withMarker(e.marker, e.body) };
    const k = parts.findIndex((x) => x.marker.toLowerCase() === e.marker.toLowerCase());
    if (k >= 0) parts[k] = p; else parts.push(p);
  }
  const full = [clean(plainRaw), ...marked.map((e) => withMarker(e.marker, e.body))].filter(Boolean).join(' ');
  return { lead: split ? split.lead : clean(plainRaw), parts, split: !!split, full };
}

/**
 * Decide where each description goes.
 *  groups:   [{ n, members: [figure, …] }] for figures already tagged, where
 *            members[0] is the main figure and members[k].marker its marker.
 *  untagged: Map(n -> { page, images: [{ id, bbox }] }) of untagged images
 *            found above the PDF's own "Figure n" caption, in reading order.
 * Returns rows { fig|null, create|null, label, text, status, note } with status
 *  fill | replace | same | deco | tag | missing | skip | overridden.
 */
export function planBatch(entries, groups, untagged = new Map()) {
  const byNum = new Map();
  const rows = [];
  for (const e of entries) {
    if (e.skip) {
      rows.push({ fig: null, label: e.label, text: e.body, status: 'skip', note: 'Only figures are tagged here. Tables need Table tags.' });
      continue;
    }
    if (!byNum.has(e.num)) byNum.set(e.num, { plain: [], marked: [] });
    byNum.get(e.num)[e.marker ? 'marked' : 'plain'].push(e);
  }
  const assigned = new Map(); // fig -> row

  const put = (fig, label, text, note = '') => {
    if (assigned.has(fig)) assigned.get(fig).status = 'overridden';
    const row = { fig, label, text, note, status: '' };
    if (fig.decorative) row.status = 'deco';
    else if (fig.alt.trim() === text) row.status = 'same';
    else row.status = fig.alt.trim() ? 'replace' : 'fill';
    assigned.set(fig, row);
    rows.push(row);
  };
  const create = (page, images, label, text, note = '') => rows.push({
    fig: null, create: { page, itemIds: images.map((i) => i.id), bbox: unionBox(images.map((i) => i.bbox)) },
    label, text, note, status: 'tag',
  });
  const missing = (label, text, note) => rows.push({ fig: null, label, text, status: 'missing', note });

  for (const [num, { plain, marked }] of byNum) {
    const g = groups.find((x) => x.n === num);
    const { lead, parts, split, full } = collectParts(plain, marked);

    if (!g) {
      const un = untagged.get(num);
      if (!un) {
        missing(`Figure ${num}`, full, `No Figure ${num} tag or captioned image found. Tag it by hand (Draw box), then run batch again.`);
        continue;
      }
      const imgs = un.images;
      if (parts.length > 1 && parts.length === imgs.length) {
        parts.forEach((p, k) => create(un.page, [imgs[k]], `Figure ${num} (${p.marker})`,
          (k === 0 && lead ? lead + ' ' : '') + withMarker(p.marker, p.text)));
      } else {
        let note = '';
        if (parts.length > 1 && imgs.length > 1) note = `Found ${imgs.length} image${imgs.length === 1 ? '' : 's'} for ${parts.length} subfigure descriptions, so they are tagged together as one figure.`;
        else if (imgs.length > 1) note = `${imgs.length} images are tagged together as one figure.`;
        create(un.page, imgs, `Figure ${num}`, full, note);
      }
      continue;
    }

    // Single figure tag: everything for this number goes into one alt text.
    if (g.members.length === 1) {
      put(g.members[0], g.members[0].label, full,
        marked.length ? 'The document tags this figure as one image, so the subfigure texts were combined.' : '');
      continue;
    }

    // A group of subfigure tags.
    const scheme = markerScheme(g.members.map((f) => f.marker).filter(Boolean));
    const texts = new Array(g.members.length).fill(null);
    const extras = [];
    for (const p of parts) {
      const k = g.members.findIndex((f) => f.marker && f.marker.toLowerCase() === p.marker.toLowerCase());
      const idx = k >= 0 ? k : markerIndex(p.marker, scheme) - 1;
      if (idx >= 0 && idx < g.members.length) texts[idx] = withMarker(p.marker, p.text);
      else extras.push(p);
    }
    let note0 = '';
    if (lead) {
      if (texts[0] == null && !split && !marked.length) note0 = 'No (a), (b)… markers found, so all of it went to the first subfigure.';
      texts[0] = texts[0] == null ? lead : `${lead} ${texts[0]}`;
    }
    texts.forEach((t, k) => { if (t != null) put(g.members[k], g.members[k].label, t, k === 0 ? note0 : ''); });
    for (const x of extras) missing(`Figure ${num} (${x.marker})`, x.text, `Figure ${num} has only ${g.members.length} subfigure tags.`);
  }
  return rows;
}
