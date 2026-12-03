// log_check core — browser/Node port of logcore.py.
//
// Pure logic: ADIF/Cabrillo parsing, ARRL-DXCC -> ITU country resolution with
// rarity, and the exchange-consistency analysis. No DOM here, so it runs the
// same in the browser (app.js) and under Node (test_logcore.mjs). Lookup tables
// are injected with init() because a static site can't read files at import
// time the way the Python module does.
//
// This is a deliberate re-implementation of logcore.py; the two must stay in
// step. test_logcore.mjs mirrors test_log_check.py to keep them honest.

// --- injected lookup state -------------------------------------------------
let DXCC = {};        // prefix -> {entity, cont, code, cq, itu, ...}
let ITU = {};         // 2-char series -> {country, cont, lat, lon}
let DXCC_CODE = {};   // entity name -> code
let ENTITY_REC = {};  // entity name -> full record (with cq/itu zones)
let RARE = {};        // code (string) -> rank
let CTY = null;       // cty.json (hamcore): {version, entities, prefix, exact}

const _entityCache = new Map();
const _rareCache = new Map();
const _callCache = new Map();

export function init({ dxcc, itu, rare, cty }) {
  DXCC = (dxcc && dxcc.lookup) || {};
  ITU = (itu && itu.lookup) || {};
  DXCC_CODE = {};
  ENTITY_REC = {};
  for (const e of (dxcc && dxcc.entities) || []) {
    DXCC_CODE[e.entity] = e.code;
    ENTITY_REC[e.entity] = e;
  }
  RARE = (rare && rare.rare) || {};
  CTY = cty || null;
  _entityCache.clear();
  _rareCache.clear();
  _callCache.clear();
}

// ==========================================================================
// ADIF / Cabrillo parsing
// ==========================================================================

export function parseAdifRecords(text) {
  const eoh = /<EOH>/i.exec(text);
  let pos = eoh ? eoh.index + eoh[0].length : 0;
  const re = /<([A-Za-z0-9_]+)(?::(\d+))?(?::[A-Za-z])?>/g;
  const records = [];
  let current = {};
  while (true) {
    re.lastIndex = pos;
    const m = re.exec(text);
    if (!m) break;
    const name = m[1].toUpperCase();
    const length = m[2];
    pos = re.lastIndex;
    if (name === "EOR") {
      if (Object.keys(current).length) { records.push(current); current = {}; }
      continue;
    }
    if (name === "EOH") continue;
    if (length !== undefined) {
      const ln = parseInt(length, 10);
      current[name] = text.slice(pos, pos + ln);
      pos += ln;
    } else {
      current[name] = "";
    }
  }
  if (Object.keys(current).length) records.push(current);
  return records;
}

export function serializeQso(qso) {
  const parts = [];
  for (const [key, raw] of Object.entries(qso)) {
    if (key.startsWith("_")) continue;
    const val = raw == null ? "" : String(raw);
    parts.push(`<${key.toUpperCase()}:${val.length}>${val}`);
  }
  parts.push("<EOR>");
  return parts.join(" ");
}

export function serializeAdif(records, headerComment = "log_check export") {
  const d = new Date();
  const p = (n) => String(n).padStart(2, "0");
  const stamp = `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())} ` +
                `${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`;
  const head = `${headerComment}\n<ADIF_VER:5>3.1.0 <PROGRAMID:9>log_check ` +
               `<CREATED_TIMESTAMP:15>${stamp} <EOH>\n`;
  return head + records.map(serializeQso).join("\n") + "\n";
}

// UTC timestamp (ms) for ordering, or null if date/time missing/invalid.
export function qsoDatetime(qso) {
  const d = ((qso.QSO_DATE || "") + "").trim();
  let t = ((qso.TIME_ON || "") + "").trim();
  if (d.length !== 8) return null;
  t = (t + "000000").slice(0, 6);
  const yr = +d.slice(0, 4), mo = +d.slice(4, 6), da = +d.slice(6, 8);
  const hh = +t.slice(0, 2), mi = +t.slice(2, 4), ss = +t.slice(4, 6);
  if ([yr, mo, da, hh, mi, ss].some(Number.isNaN)) return null;
  if (mo < 1 || mo > 12 || da < 1 || da > 31 || hh > 23 || mi > 59 || ss > 59) return null;
  const dt = Date.UTC(yr, mo - 1, da, hh, mi, ss);
  return Number.isNaN(dt) ? null : dt;
}

// --- Cabrillo --------------------------------------------------------------
const BAND_EDGES = [
  [1800, 2000, "160M"], [3500, 4000, "80M"], [5250, 5450, "60M"],
  [7000, 7300, "40M"], [10100, 10150, "30M"], [14000, 14350, "20M"],
  [18068, 18168, "17M"], [21000, 21450, "15M"], [24890, 24990, "12M"],
  [28000, 29700, "10M"], [50000, 54000, "6M"], [70000, 71000, "4M"],
  [144000, 148000, "2M"], [420000, 450000, "70CM"],
];
const CAB_MODE = { CW: "CW", PH: "SSB", SSB: "SSB", RY: "RTTY", RTTY: "RTTY",
                   FM: "FM", DG: "DATA", DI: "DATA" };

function khzToBand(khz) {
  const f = parseFloat(khz);
  if (Number.isNaN(f)) return "";
  for (const [lo, hi, name] of BAND_EDGES) if (f >= lo && f <= hi) return name;
  return "";
}

function isCallsign(tok) {
  const t = (tok || "").toUpperCase();
  return t.length >= 3 && t.length <= 12 && /[A-Z]/.test(t) && /[0-9]/.test(t) &&
         /^[A-Z0-9/]+$/.test(t);
}

// Returns [call, rcvdTokens, callIdx]; callIdx (-1 if not located) lets save
// rebuild the line verbatim.
function cabrilloSplit(body) {
  if (body.length < 7) return [null, [], -1];
  let idx = 5 + Math.floor((body.length - 6) / 2);
  let cand = idx < body.length ? body[idx] : null;
  if (!(cand && isCallsign(cand))) {
    const shaped = body.slice(4).filter(isCallsign);
    cand = shaped.length >= 2 ? shaped[1] : cand;
    if (cand == null) return [cand, [], -1];
    idx = body.indexOf(cand);
    if (idx < 0) return [cand, [], -1];
  }
  return [cand, body.slice(idx + 1), idx];
}

export function parseCabrilloRecords(text) {
  const records = [];
  const lines = text.split(/\r?\n/);
  for (let lineno = 0; lineno < lines.length; lineno++) {
    const s = lines[lineno].trim();
    if (!s || !s.toUpperCase().startsWith("QSO:")) continue;
    const body = s.split(/\s+/).slice(1);
    if (body.length < 6) continue;
    const freq = body[0], mode = body[1].toUpperCase(), d = body[2], t = body[3];
    const [call, rcvd, callIdx] = cabrilloSplit(body);
    if (!call) continue;
    const ds = d.replace(/-/g, "");
    if (ds.length !== 8 || !(t.length === 4 || t.length === 6)) continue;
    const rst = rcvd.length && /^\d{2,3}$/.test(rcvd[0]) ? rcvd[0] : "";
    const exch = rst ? rcvd.slice(1) : rcvd;
    records.push({
      CALL: call.toUpperCase(), QSO_DATE: ds,
      TIME_ON: t.length === 4 ? t + "00" : t,
      BAND: khzToBand(freq), FREQ: freq, MODE: CAB_MODE[mode] || mode,
      RST_RCVD: rst, SRX_STRING: exch.join(" "),
      // Bookkeeping for verbatim Cabrillo round-trip on save (serializeCabrillo);
      // never written to ADIF (leading underscore).
      _CAB_BODY: body, _CAB_CALL_IDX: callIdx, _CAB_RCVD_IDX: callIdx + 1,
      _CAB_LINE: lineno,
    });
  }
  return records;
}

export function recordsFromText(text) {
  if (/<EOH>/i.test(text) || /<CALL/i.test(text)) return parseAdifRecords(text);
  if (/^\s*QSO:/im.test(text) || text.toUpperCase().includes("START-OF-LOG"))
    return parseCabrilloRecords(text);
  const recs = parseAdifRecords(text);
  return recs.length ? recs : parseCabrilloRecords(text);
}

// 'adif' | 'cabrillo' — mirrors recordsFromText so Save can preserve the input
// format (ADIF in → ADIF out, Cabrillo .log in → Cabrillo out).
export function detectFormat(text) {
  if (/<EOH>/i.test(text) || /<CALL/i.test(text)) return "adif";
  if (/^\s*QSO:/im.test(text) || text.toUpperCase().includes("START-OF-LOG"))
    return "cabrillo";
  return parseAdifRecords(text).length ? "adif" : "cabrillo";
}

function rebuildCabrilloLine(rec, originalLine) {
  const orig = rec._CAB_BODY;
  if (!orig || !orig.length) return originalLine;
  const body = orig.slice();
  const ci = rec._CAB_CALL_IDX != null ? rec._CAB_CALL_IDX : -1;
  const ri = rec._CAB_RCVD_IDX != null ? rec._CAB_RCVD_IDX : body.length;
  if (ci >= 0 && ci < body.length) body[ci] = rec.CALL || "";
  const d = rec.QSO_DATE || "";
  if (d.length === 8 && body.length > 2)
    body[2] = `${d.slice(0, 4)}-${d.slice(4, 6)}-${d.slice(6, 8)}`;
  const t = (rec.TIME_ON || "").replace(/:/g, "");
  if (t && body.length > 3) body[3] = t.slice(0, 4);
  const rcvd = [];
  if (rec.RST_RCVD) rcvd.push(rec.RST_RCVD);
  for (const tok of (rec.SRX_STRING || "").split(/\s+/)) if (tok) rcvd.push(tok);
  const rebuilt = body.slice(0, ri).concat(rcvd);
  // Untouched QSO: pass the original line through verbatim so a no-edit save
  // preserves the file's column alignment and trailing whitespace exactly.
  if (rebuilt.length === orig.length && rebuilt.every((v, k) => v === orig[k]))
    return originalLine;
  // Edited QSO: splice the new values into the original line in place so the
  // column alignment matches the untouched lines (only when the token count is
  // unchanged, which holds for every value edit; else fall back to single space).
  const spans = tokenSpans(originalLine, orig);
  if (!spans || rebuilt.length !== orig.length) return "QSO: " + rebuilt.join(" ");
  let out = originalLine.slice(0, spans[0][0]);          // "QSO:" + leading pad
  for (let i = 0; i < spans.length; i++) {
    out += rebuilt[i];
    const gapEnd = i + 1 < spans.length ? spans[i + 1][0] : originalLine.length;
    let gap = originalLine.slice(spans[i][1], gapEnd);   // spaces after token
    const delta = rebuilt[i].length - orig[i].length;    // absorb length change
    if (delta && gap) {                                  // in the trailing pad so
      const floor = i + 1 === spans.length ? 0 : 1;      // next column stays put
      gap = " ".repeat(Math.max(floor, gap.length - delta));
    }
    out += gap;
  }
  return out;
}

// [start, end] char span of each token in `line`, scanning left to right, or
// null if a token can't be located (then the caller reformats instead).
function tokenSpans(line, tokens) {
  const spans = [];
  let pos = 0;
  for (const tok of tokens) {
    const i = line.indexOf(tok, pos);
    if (i < 0) return null;
    spans.push([i, i + tok.length]);
    pos = i + tok.length;
  }
  return spans;
}

// Write `records` back as Cabrillo, preserving the original file: header,
// footer, comments and X-QSO lines stay verbatim; each QSO: line is rebuilt in
// place, deleted QSOs drop their line, unparsed QSO: lines are left untouched.
// Original line endings (CRLF vs LF) and the trailing newline are preserved.
export function serializeCabrillo(records, originalText) {
  const nl = originalText.includes("\r\n") ? "\r\n" : "\n";
  const lines = originalText.split(/\r?\n/);
  const parsedLines = new Set(parseCabrilloRecords(originalText).map((r) => r._CAB_LINE));
  const surviving = new Map();
  for (const r of records) if (r._CAB_LINE != null) surviving.set(r._CAB_LINE, r);
  const out = [];
  for (let i = 0; i < lines.length; i++) {
    if (lines[i].trim().toUpperCase().startsWith("QSO:")) {
      if (surviving.has(i)) out.push(rebuildCabrilloLine(surviving.get(i), lines[i]));
      else if (parsedLines.has(i)) continue;     // deleted QSO
      else out.push(lines[i]);                    // unparsed QSO line, keep
    } else {
      out.push(lines[i]);
    }
  }
  // split(/\r?\n/) leaves a trailing "" when the text ended with a newline, so
  // join alone restores the original trailing newline (no extra one appended).
  return out.join(nl);
}

// ==========================================================================
// DXCC / ITU resolution + rarity
// ==========================================================================

const SUFFIXES = new Set(["P", "M", "MM", "AM", "QRP", "A", "B"]);

function callCores(call) {
  call = (call || "").toUpperCase().trim();
  if (!call.includes("/")) return call ? [call] : [];
  const parts = call.split("/").filter((p) => p && !SUFFIXES.has(p) && /[A-Z]/.test(p));
  parts.sort((a, b) => a.length - b.length);
  return parts.length ? parts : [call.replace(/\//g, "")];
}

function leadingAlpha(head) {
  let i = 0;
  while (i < head.length && /[A-Z]/.test(head[i])) i++;
  return i;
}

function lookupHead(core) {
  if (core in DXCC) return [DXCC[core], core, core];   // full-call key (KH7K=Kure)
  const m = /^([A-Z0-9]+?\d)/.exec(core);
  const head = m ? m[1] : core;
  for (let n = head.length; n >= 1; n--) {
    const key = head.slice(0, n);
    if (key in DXCC) return [DXCC[key], key, head];
  }
  return [null, null, null];
}

// --------------------------------------------------------------------------
// cty.dat resolution — mirror of hamcore/cty.py (the country file N1MM and
// CBS score with: call-area / island splits, WAE countries, exact calls)
// --------------------------------------------------------------------------
const CTY_MAINLAND = new Set(["United States", "Canada"]);
const CTY_SKIP = new Set(["P", "M", "MM", "AM", "QRP", "A", "R", "B", "LH", "J", "LGT"]);
const CTY_AREA = /^(\d?[A-Z]{1,2})\d/;
const KG4_US = /^KG4[A-Z]{3}$/;
const EXACT_WINDOW_DAYS = 365;

function ctyRec(row) {
  const r = Object.assign({}, CTY.entities[row[0]]);
  if (row.length > 1 && row[1] !== null) r.cq = row[1];
  if (row.length > 2 && row[2] !== null) r.itu = row[2];
  if (row.length > 3 && row[3] !== null) r.cont = row[3];
  return r;
}
function ctyLookup(base) {
  if (KG4_US.test(base)) base = "K4" + base.slice(3);
  for (let n = base.length; n > 0; n--) {
    const row = CTY.prefix[base.slice(0, n)];
    if (row !== undefined) return ctyRec(row);
  }
  return null;
}
function ctyKeepExact(call, exact) {
  // old log: drop only entries that move a call TO the US/VE mainland
  if (exact) return true;
  const e = CTY.entities[CTY.exact[call][0]].name;
  if (!CTY_MAINLAND.has(e)) return true;
  const p = ctyLookup(call);
  return p === null || p.name === e;
}
export function ctyExactFor(qsoDate) {
  if (!qsoDate || !CTY || !CTY.version) return true;
  const m = /^(\d{4})(\d{2})(\d{2})/.exec(String(qsoDate));
  if (!m) return true;
  const [vy, vm, vd] = CTY.version.split("-").map(Number);
  const days = (Date.UTC(vy, vm - 1, vd) - Date.UTC(+m[1], +m[2] - 1, +m[3])) / 86400000;
  return days <= EXACT_WINDOW_DAYS;
}
export function ctyResolve(call, exact = true) {
  if (!CTY) return null;
  call = (call || "").toUpperCase().trim();
  if (!call) return null;
  const has = (c) => Object.prototype.hasOwnProperty.call(CTY.exact, c);
  if (has(call) && ctyKeepExact(call, exact)) return ctyRec(CTY.exact[call]);
  const parts = call.split("/").filter(p => p);
  if (parts.length === 1) return ctyLookup(call);
  const cand = parts.filter(p => !CTY_SKIP.has(p));
  if (!cand.length) return ctyLookup(parts[0]);
  let hi = 0;
  for (let i = 1; i < cand.length; i++) if (cand[i].length > cand[hi].length) hi = i;
  const home = cand[hi];
  const isNum = (p) => /^\d+$/.test(p);
  const digits = cand.filter(isNum);
  const others = cand.filter((p, i) => i !== hi && !isNum(p));
  if (others.length) {
    let lo = others[0];
    for (const o of others) if (o.length < lo.length) lo = o;
    const r = ctyLookup(lo);
    if (r) return r;
  }
  if (digits.length) {
    const moved = home.replace(CTY_AREA, (_, a) => a + digits[0]);
    const r = ctyLookup(moved);
    if (r) return r;
  }
  if (has(home) && ctyKeepExact(home, exact)) return ctyRec(CTY.exact[home]);
  return ctyLookup(home);
}
// cty.dat hit as a dxcc.json-shaped record (see _cty_rec in logcore.py): the
// zone sets stay dxcc.json's; cty's own zone is added, never used alone.
function ctyAsRec(r) {
  const base = ENTITY_REC[r.dxcc];
  const rec = base ? Object.assign({}, base)
    : { entity: r.dxcc, cq: String(r.cq), itu: String(r.itu), cont: r.cont, lat: r.lat, lon: r.lon };
  rec.code = r.code;
  rec.cty_cq = r.cq;
  rec.cty_itu = r.itu;
  return rec;
}

// Curated fixes for coarse dxcc.json prefixes — call-area splits the table maps
// to the parent entity (and hence wrong zone). See logcore.py for the rationale.
const PREFIX_OVERRIDES = [
  [/^KP[34]/, "Puerto Rico"],
  [/^KP2/, "Virgin Is."],
  [/^[AKNW]H6/, "Hawaii"],
  [/^[AKNW]H7(?!K)/, "Hawaii"],            // KH7K = rare Kure, leave it
  [/^[AKNW]H2/, "Guam"],
  [/^[AKNW]H0/, "Mariana Is."],
  [/^[AKNW]L\d/, "Alaska"],
  [/^E[A-H]8/, "Canary Is."],
  [/^E[A-H]9/, "Ceuta & Melilla"],
  [/^(?:R[A-Z]?|U[A-I])[890]/, "Asiatic Russia"],
  [/^(?:R[A-Z]?|U[A-I])2F/, "Kaliningrad"],
  [/^R1(?!F)/, "European Russia"],
  [/^(?:R[A-Z]?|U[A-I])[2-7]/, "European Russia"],
];

function overrideEntity(call) {
  for (const core of callCores(call))
    for (const [rx, ent] of PREFIX_OVERRIDES) if (rx.test(core)) return ent;
  return "";
}

function dxccMatch(call, exact = true) {
  const r = ctyResolve(call, exact);       // cty.dat first, as in logcore.py
  if (r) return [ctyAsRec(r), true];
  const ent = overrideEntity(call);
  if (ent) return [ENTITY_REC[ent] || { entity: ent }, true];
  for (const core of callCores(call)) {
    const [rec, key, head] = lookupHead(core);
    if (rec) return [rec, key.length >= leadingAlpha(head)];
  }
  return [null, false];
}

function resolveItu(call) {
  for (const core of callCores(call)) {
    const rec = ITU[core.slice(0, 2)];
    if (rec && rec.cont) return rec;
  }
  return null;
}

export function entityOf(call, exact = true) {
  const ck = call + "|" + exact;
  if (_entityCache.has(ck)) return _entityCache.get(ck);
  let out;
  const [rec, confident] = dxccMatch(call, exact);
  if (rec && confident) {
    out = rec.entity || "";
  } else {
    const irec = resolveItu(call);
    out = irec && irec.country ? irec.country : (rec ? rec.entity || "" : "");
  }
  _entityCache.set(ck, out);
  return out;
}

export function rareRank(call, exact = true) {
  const ck = call + "|" + exact;
  if (_rareCache.has(ck)) return _rareCache.get(ck);
  let out = null;
  const [rec, confident] = dxccMatch(call, exact);
  if (rec && confident) {
    const code = rec.code || DXCC_CODE[rec.entity];
    if (code != null && String(code) in RARE) out = parseInt(RARE[String(code)], 10);
  }
  _rareCache.set(ck, out);
  return out;
}

// ==========================================================================
// Zone vs. entity  /  callsign plausibility  /  near-dupe (UBN)
// ==========================================================================

function parseZones(spec) {
  if (!spec) return null;
  const out = new Set();
  for (let tok of String(spec).split(",")) {
    tok = tok.trim();
    const m = /^(\d+)-(\d+)$/.exec(tok);
    if (m) {
      const a = +m[1], b = +m[2];
      for (let z = Math.min(a, b); z <= Math.max(a, b); z++) out.add(z);
    } else if (/^\d+$/.test(tok)) {
      out.add(+tok);
    }
  }
  return out.size ? out : null;
}

export function expectedZones(call, kind, exact = true) {
  const [rec, confident] = dxccMatch(call, exact);
  if (!(rec && confident)) return null;
  const zs = parseZones(rec[kind]);
  const extra = rec["cty_" + kind];
  if (zs && extra != null) zs.add(+extra);
  return zs;
}

export function zoneProblem(qso) {
  const call = qso.CALL || "";
  const exact = ctyExactFor(qso.QSO_DATE);
  for (const [field, kind] of [["CQZ", "cq"], ["ITUZ", "itu"]]) {
    const v = ((qso[field] || "") + "").trim();
    if (!(v && /^\d+$/.test(v))) continue;
    const exp = expectedZones(call, kind, exact);
    if (exp && !exp.has(+v)) return { field, logged: +v, exp };
    return null;
  }
  return null;
}

export function callProblem(call) {
  if (_callCache.has(call)) return _callCache.get(call);
  const c = (call || "").toUpperCase().trim();
  let out;
  if (!(c.length >= 3 && c.length <= 15 && /^[A-Z0-9/]+$/.test(c)
        && /[A-Z]/.test(c) && /[0-9]/.test(c))) out = "malformed";
  else out = entityOf(c) ? "" : "unresolved";
  _callCache.set(call, out);
  return out;
}

function suffixSplit(call) {
  let last = -1;
  for (let i = 0; i < call.length; i++) if (/[0-9]/.test(call[i])) last = i;
  if (last < 0 || last === call.length - 1) return null;
  return [call.slice(0, last + 1), call.slice(last + 1)];
}

export function nearDupes(records, freqMin = 3, suffixMin = 3) {
  const counts = new Map();
  for (const r of records) {
    const c = ((r.CALL || "") + "").toUpperCase().trim();
    if (c) counts.set(c, (counts.get(c) || 0) + 1);
  }
  const byPrefix = new Map();
  const anchors = [...counts.entries()].filter(([, n]) => n >= freqMin)
    .sort((a, b) => b[1] - a[1]).map((e) => e[0]);
  for (const c of anchors) {
    const sp = suffixSplit(c);
    if (sp && sp[1].length >= suffixMin) {
      if (!byPrefix.has(sp[0])) byPrefix.set(sp[0], []);
      byPrefix.get(sp[0]).push([c, sp[1]]);
    }
  }
  const out = new Map();
  for (const [call, n] of counts) {
    if (n !== 1) continue;
    const sp = suffixSplit(call);
    if (!sp || sp[1].length < suffixMin) continue;
    const [pre, suf] = sp;
    for (const [anchor, asuf] of byPrefix.get(pre) || []) {
      if (asuf.length === suf.length) {
        let d = 0;
        for (let i = 0; i < suf.length; i++) if (suf[i] !== asuf[i]) d++;
        if (d === 1) { out.set(call, anchor); break; }
      }
    }
  }
  return out;
}

// ==========================================================================
// Exchange field analysis
// ==========================================================================

const NON_EXCHANGE = new Set([
  "CALL", "QSO_DATE", "QSO_DATE_OFF", "TIME_ON", "TIME_OFF", "BAND", "BAND_RX",
  "FREQ", "FREQ_RX", "MODE", "SUBMODE", "RST_SENT", "STX", "STX_STRING",
  "STATION_CALLSIGN", "OPERATOR", "OWNER_CALLSIGN", "MY_GRIDSQUARE",
  "CONTEST_ID", "PFX", "QSL_RCVD", "QSL_SENT", "ID",
]);

const EXCHANGE_PRIORITY = [
  "SRX_STRING", "SRX", "RX_PWR", "STATE", "ARRL_SECT", "VE_PROV", "WPX_PREFIX",
  "CQZ", "ITUZ", "GRIDSQUARE", "CLASS", "PRECEDENCE", "CHECK", "NAME", "AGE",
  "RST_RCVD",
];

function val(qso, field) {
  return ((qso[field] || "") + "").trim();
}

export function exchangeCandidates(records) {
  const counts = new Map();
  for (const r of records)
    for (const k of Object.keys(r)) {
      if (k.startsWith("_") || k.startsWith("APP_") || NON_EXCHANGE.has(k)) continue;
      if (((r[k] || "") + "").trim()) counts.set(k, (counts.get(k) || 0) + 1);
    }
  return [...counts.entries()].sort((a, b) => b[1] - a[1]).map((e) => e[0]);
}

export function detectExchangeField(records) {
  if (!records.length) return "";
  const cands = exchangeCandidates(records);
  const present = new Set(cands);
  const n = records.length;
  for (const field of EXCHANGE_PRIORITY) {
    if (present.has(field)) {
      let filled = 0;
      for (const r of records) if (val(r, field)) filled++;
      if (filled >= 0.4 * n) return field;
    }
  }
  return cands.length ? cands[0] : "";
}

function distinctRatio(records, field) {
  const vals = [];
  for (const r of records) { const v = val(r, field); if (v) vals.push(v); }
  if (!vals.length) return 1.0;
  return new Set(vals).size / vals.length;
}

// Most common value in an array (ties -> first encountered, like Counter).
function topValue(arr) {
  const c = new Map();
  for (const v of arr) c.set(v, (c.get(v) || 0) + 1);
  let best = null, bn = -1;
  for (const [v, n] of c) if (n > bn) { bn = n; best = v; }
  return [best, bn];
}

export function analyze(records, exchangeField = null, opts = {}) {
  const { fixedThreshold = 0.9, serialThreshold = 0.5, forceExchange = false } = opts;
  const field = exchangeField != null ? exchangeField : detectExchangeField(records);

  const per = records.map((r) => ({
    entity: entityOf(r.CALL || "", ctyExactFor(r.QSO_DATE)),
    rank: rareRank(r.CALL || "", ctyExactFor(r.QSO_DATE)),
    exch: field ? val(r, field) : "", exch_bust: false,
    zone_bust: false, zone_exp: "", zone_logged: "",
    call_bad: callProblem(r.CALL || ""), dupe_of: "",
  }));
  const rareCount = per.filter((p) => p.rank != null).length;

  // zone vs. entity, and UBN near-dupe
  records.forEach((r, i) => {
    const zp = zoneProblem(r);
    if (zp) {
      per[i].zone_bust = true;
      per[i].zone_logged = `${zp.field}=${zp.logged}`;
      per[i].zone_exp = [...zp.exp].sort((a, b) => a - b).join(",");
    }
  });
  const dupes = nearDupes(records);
  records.forEach((r, i) => {
    const sug = dupes.get(((r.CALL || "") + "").toUpperCase().trim());
    if (sug) per[i].dupe_of = sug;
  });

  let majVal = "", majShare = 0, isFixed = false, isSerial = false, applicable = false;
  const fixes = [];
  if (field) {
    const nonEmpty = per.map((p) => p.exch).filter((v) => v);
    if (nonEmpty.length) {
      const [v, n] = topValue(nonEmpty);
      majVal = v; majShare = n / nonEmpty.length;
    }
    isFixed = majShare >= fixedThreshold;
    isSerial = distinctRatio(records, field) > serialThreshold;
    applicable = forceExchange || isFixed || !isSerial;

    if (applicable) {
      const groups = new Map();
      records.forEach((r, i) => {
        const k = ((r.CALL || "") + "").toUpperCase().trim();
        if (!groups.has(k)) groups.set(k, []);
        groups.get(k).push(i);
      });
      for (const idxs of groups.values()) {
        idxs.sort((a, b) => {
          const da = qsoDatetime(records[a]), db = qsoDatetime(records[b]);
          const va = da == null ? -Infinity : da, vb = db == null ? -Infinity : db;
          return va - vb || a - b;
        });
        const vals = idxs.map((i) => per[i].exch);
        const nonempty = vals.filter((v) => v);
        if (new Set(nonempty).size > 1 || (vals.includes("") && nonempty.length)) {
          const [gm] = topValue(nonempty);
          for (const i of idxs) if (per[i].exch !== gm) per[i].exch_bust = true;
        }
        if (isFixed)
          for (const i of idxs)
            if (per[i].exch && per[i].exch !== majVal) per[i].exch_bust = true;
        for (const f of groupFixes(idxs, vals)) fixes.push(f);
      }
    }
  }

  return {
    per_record: per, exchange_field: field, majority_value: majVal,
    majority_share: majShare, is_fixed: isFixed, is_serial: isSerial,
    exch_applicable: applicable, rare_count: rareCount,
    bust_count: per.filter((p) => p.exch_bust).length, fixes,
    zone_count: per.filter((p) => p.zone_bust).length,
    callbad_count: per.filter((p) => p.call_bad).length,
    dupe_count: per.filter((p) => p.dupe_of).length,
  };
}

// One callsign group's auto-fix proposals (see logcore._group_fixes).
function groupFixes(idxs, vals) {
  const n = vals.length;
  if (n < 2) return [];
  // Exactly two QSOs that disagree: no majority to lean on, so treat the more
  // recent exchange as correct and propose changing the older QSO to match it.
  if (n === 2) {
    const [oldv, newv] = vals;
    return oldv && newv && oldv !== newv ? [[idxs[0], oldv, newv]] : [];
  }
  const x = vals[n - 1];
  if (!x) return [];
  let suffix = 0;
  for (let i = n - 1; i >= 0; i--) { if (vals[i] === x) suffix++; else break; }
  if (vals.filter((v) => v === x).length !== suffix) return [];
  const nOther = n - suffix;
  if (nOther === 0 || suffix <= nOther) return [];
  const out = [];
  for (let i = 0; i < nOther; i++) if (vals[i] !== x) out.push([idxs[i], vals[i], x]);
  return out;
}

export function applyFixes(records, field, fixes) {
  let applied = 0;
  for (const [i, , nw] of fixes)
    if (i >= 0 && i < records.length) { records[i][field] = nw; applied++; }
  return applied;
}

// ==========================================================================
// Change report — a plain-text record of exactly what was edited, written
// alongside the saved log so the operator (and a contest committee) can see
// the before/after at a glance. Pure functions, mirrored in logcore.py.
// ==========================================================================

// Plain-text version of the on-screen summary line (no HTML markup).
export function summaryText(result, count) {
  const r = result;
  const parts = [`${count} QSOs`, `${r.rare_count} rare DXCC`];
  if (r.exchange_field) {
    if (r.exch_applicable) {
      const pct = Math.round(r.majority_share * 100);
      const fixed = r.is_fixed ? `FIXED at '${r.majority_value}' (${pct}%)`
                               : `top '${r.majority_value}' ${pct}%`;
      parts.push(`exchange '${r.exchange_field}' [${fixed}] — ` +
                 `${r.bust_count} busts, ${r.fixes.length} auto-fixable`);
    } else {
      parts.push(`exchange '${r.exchange_field}' looks like serial numbers — check skipped`);
    }
  } else {
    parts.push("no exchange field selected");
  }
  parts.push(`${r.zone_count} zone, ${r.callbad_count} bad-call, ${r.dupe_count} near-dupe`);
  return parts.join(" | ");
}

function qsoDesc(r) {
  return [r.BAND, r.MODE, r.QSO_DATE, r.TIME_ON].filter(Boolean).join(" ");
}

// Field-level changes between two record lists tagged with a stable `_LCID`
// (the UI tags each record at load, so edits/deletes preserve identity).
// Returns { modified, removed, added }; `n` is the 1-based row in the original
// log (removed/modified) or the saved log (added).
export function changeDetails(orig, cur) {
  const fieldsOf = (r) => Object.keys(r).filter((k) => !k.startsWith("_"));
  const curById = new Map();
  cur.forEach((r) => { if (r._LCID != null) curById.set(r._LCID, r); });
  const origIds = new Set(orig.map((r) => r._LCID).filter((x) => x != null));

  const modified = [], removed = [];
  orig.forEach((o, i) => {
    const c = o._LCID != null ? curById.get(o._LCID) : null;
    if (!c) { removed.push({ n: i + 1, call: o.CALL || "?", desc: qsoDesc(o) }); return; }
    const keys = [...new Set([...fieldsOf(o), ...fieldsOf(c)])].sort();
    const fields = [];
    for (const k of keys) {
      const a = o[k] == null ? "" : String(o[k]);
      const b = c[k] == null ? "" : String(c[k]);
      if (a !== b) fields.push({ key: k, from: a, to: b });
    }
    if (fields.length) modified.push({ n: i + 1, call: c.CALL || o.CALL || "?", fields });
  });
  const added = [];
  cur.forEach((c, i) => {
    if (c._LCID == null || !origIds.has(c._LCID))
      added.push({ n: i + 1, call: c.CALL || "?", desc: qsoDesc(c) });
  });
  return { modified, removed, added };
}

// Unified text diff of two arrays of lines. Trims the common prefix/suffix
// first (so a near-identical pair is cheap), then runs an LCS on the middle.
// Returns "" when the inputs are identical.
export function unifiedDiff(a, b, fromLabel = "original", toLabel = "modified", context = 3) {
  let lo = 0;
  while (lo < a.length && lo < b.length && a[lo] === b[lo]) lo++;
  let ha = a.length, hb = b.length;
  while (ha > lo && hb > lo && a[ha - 1] === b[hb - 1]) { ha--; hb--; }

  const ops = [];
  for (let i = 0; i < lo; i++) ops.push({ t: " ", s: a[i] });
  for (const op of lcsDiff(a.slice(lo, ha), b.slice(lo, hb))) ops.push(op);
  for (let i = ha; i < a.length; i++) ops.push({ t: " ", s: a[i] });
  if (!ops.some((o) => o.t !== " ")) return "";

  // assign 1-based source (a) and target (b) line numbers
  let al = 0, bl = 0;
  for (const o of ops) {
    if (o.t !== "+") o.a = ++al;
    if (o.t !== "-") o.b = ++bl;
  }
  // windows of `context` lines around each change, merged when they touch
  const wins = [];
  ops.forEach((o, k) => {
    if (o.t === " ") return;
    const s = Math.max(0, k - context), e = Math.min(ops.length - 1, k + context);
    if (wins.length && s <= wins[wins.length - 1][1] + 1)
      wins[wins.length - 1][1] = Math.max(wins[wins.length - 1][1], e);
    else wins.push([s, e]);
  });

  const out = [`--- ${fromLabel}`, `+++ ${toLabel}`];
  for (const [s, e] of wins) {
    let aStart = 0, aCount = 0, bStart = 0, bCount = 0;
    for (let k = s; k <= e; k++) {
      const o = ops[k];
      if (o.t !== "+") { if (!aStart) aStart = o.a; aCount++; }
      if (o.t !== "-") { if (!bStart) bStart = o.b; bCount++; }
    }
    out.push(`@@ -${aStart || 0},${aCount} +${bStart || 0},${bCount} @@`);
    for (let k = s; k <= e; k++) out.push(ops[k].t + ops[k].s);
  }
  return out.join("\n") + "\n";
}

function lcsDiff(a, b) {
  const n = a.length, m = b.length;
  if (n === 0) return b.map((s) => ({ t: "+", s }));
  if (m === 0) return a.map((s) => ({ t: "-", s }));
  if (n * m > 4_000_000)                          // pathological: coarse replace
    return [...a.map((s) => ({ t: "-", s })), ...b.map((s) => ({ t: "+", s }))];
  const w = m + 1;
  const dp = new Int32Array((n + 1) * w);
  for (let i = n - 1; i >= 0; i--)
    for (let j = m - 1; j >= 0; j--)
      dp[i * w + j] = a[i] === b[j] ? dp[(i + 1) * w + (j + 1)] + 1
        : Math.max(dp[(i + 1) * w + j], dp[i * w + (j + 1)]);
  const out = [];
  let i = 0, j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) { out.push({ t: " ", s: a[i] }); i++; j++; }
    else if (dp[(i + 1) * w + j] >= dp[i * w + (j + 1)]) { out.push({ t: "-", s: a[i] }); i++; }
    else { out.push({ t: "+", s: b[j] }); j++; }
  }
  while (i < n) out.push({ t: "-", s: a[i++] });
  while (j < m) out.push({ t: "+", s: b[j++] });
  return out;
}

// Full change-report text: header, the check-results line, a human summary of
// every edit, and a unified diff of the original vs the saved log.
export function buildChangeReport(orig, cur, opts = {}) {
  const { fileName = "log", format = "adif", srcText = "", checkSummary = "" } = opts;
  const ext = format === "cabrillo" ? ".log" : ".adi";
  const oldText = format === "cabrillo" ? serializeCabrillo(orig, srcText) : serializeAdif(orig);
  const newText = format === "cabrillo" ? serializeCabrillo(cur, srcText) : serializeAdif(cur);
  const det = changeDetails(orig, cur);

  const d = new Date();
  const p = (n) => String(n).padStart(2, "0");
  const stamp = `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ` +
                `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;

  const L = [];
  L.push("log_check — change report");
  L.push(`File:      ${fileName}${ext}`);
  L.push(`Generated: ${stamp}`);
  L.push(`Format:    ${format === "cabrillo" ? "Cabrillo" : "ADIF"}`);
  L.push("");
  if (checkSummary) { L.push("== Check results =="); L.push(checkSummary); L.push(""); }

  L.push("== Summary of changes ==");
  L.push(`QSOs: ${orig.length} (original) -> ${cur.length} (saved)`);
  L.push(`  modified: ${det.modified.length}   removed: ${det.removed.length}   ` +
         `added: ${det.added.length}`);
  L.push("");
  if (det.modified.length) {
    L.push("Modified QSOs:");
    for (const m of det.modified)
      L.push(`  #${m.n} ${m.call}  ` +
             m.fields.map((x) => `${x.key}: '${x.from}' -> '${x.to}'`).join(", "));
    L.push("");
  }
  if (det.removed.length) {
    L.push("Removed QSOs:");
    for (const r of det.removed) L.push(`  #${r.n} ${r.call}  ${r.desc}`);
    L.push("");
  }
  if (det.added.length) {
    L.push("Added QSOs:");
    for (const r of det.added) L.push(`  #${r.n} ${r.call}  ${r.desc}`);
    L.push("");
  }
  if (!det.modified.length && !det.removed.length && !det.added.length)
    L.push("(no changes — the saved log is identical to the original)\n");

  L.push("== Unified diff (original -> saved) ==");
  const diff = unifiedDiff(oldText.split("\n"), newText.split("\n"),
                           `${fileName}${ext} (original)`, `${fileName}${ext} (saved)`);
  L.push(diff || "(no differences)");
  return L.join("\n") + "\n";
}
