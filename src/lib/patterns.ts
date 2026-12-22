export type Candle = { t: number; o: number; h: number; l: number; c: number; v: number };
export type PatternType = "RBR" | "DBR" | "DBD" | "RBD";
export type Signal = {
  id: string; symbol: string; tf: string; type: PatternType; side: "BUY" | "SELL";
  boringHigh: number; boringLow: number; limit: number; sl: number; tp: number; rr: number;
  bodyRatioLegin: number; bodyRatioLegout: number; legoutIndex: 1 | 2 | 3; time: number;
  status: "PENDING" | "PLACED" | "FILLED" | "REJECTED";
};

/** TradingView ta.tr(true): first bar uses High − Low. */
export const trueRange = (c: Candle, prev?: Candle) =>
  prev ? Math.max(c.h - c.l, Math.abs(c.h - prev.c), Math.abs(c.l - prev.c)) : c.h - c.l;

/** TradingView ta.atr(period) = Wilder RMA of TR, seeded with the SMA of the first `period` TRs.
 *  Includes the candle at index i (as the indicator does). NaN while fewer than `period` candles exist. */
export function atrSeries(candles: Candle[], period = 14, upTo = candles.length - 1): number[] {
  const out: number[] = [];
  let sum = 0, atr = NaN;
  for (let k = 0; k <= upTo && k < candles.length; k++) {
    const tr = trueRange(candles[k]!, candles[k - 1]);
    if (k < period - 1) { sum += tr; out.push(NaN); continue; }
    if (k === period - 1) atr = (sum + tr) / period;
    else atr = (atr * (period - 1) + tr) / period;
    out.push(atr);
  }
  return out;
}
export const atrAt = (candles: Candle[], i: number, period = 14) => atrSeries(candles, period, i)[i] ?? NaN;

/** Body share of the full range (0..1). 0.6 => body:wick 60:40. */
export const bodyRatio = (c: Candle) => (c.h - c.l === 0 ? 0 : Math.abs(c.c - c.o) / (c.h - c.l));
export const MIN_BODY_RATIO = 0.6;
export const gradeBody = (r: number) => (r >= 0.8 ? "Perfect" : r >= 0.7 ? "Average" : r >= 0.6 ? "Normal" : "Weak");

export const ATR_PERIODS = [14, 100] as const;
export const MAX_BORING = 3;
export const BORING_MAX_BODY = 0.5;

/** Candle size = wick to wick (high - low). */
export const candleSize = (c: Candle) => c.h - c.l;
export const MAX_LEGOUT = 3;
export const FRESH_LOOKBACK = 20; // candles before the legin checked by the fresh zone filter

const FIAT = new Set(["USD", "EUR", "GBP", "JPY", "CHF", "AUD", "CAD", "NZD", "SGD", "HKD", "MXN", "ZAR", "TRY", "NOK", "SEK", "DKK", "PLN", "CNH", "HUF", "CZK"]);
/** Unit a per-ticker buffer is typed in, and its size in price. Forex = pips, metals/crypto = quote currency, the rest = points.
 *  Mirrored by buffer_unit in vps/app/patterns.py. */
export function bufferUnit(symbol: string): { unit: string; size: number } {
  const s = symbol.toUpperCase().replace(/[^A-Z0-9]/g, "");
  const quote = s.slice(3, 6);
  if (s.length === 6 && FIAT.has(s.slice(0, 3)) && FIAT.has(quote)) return { unit: "pips", size: quote === "JPY" || quote === "HUF" ? 0.01 : 0.0001 };
  if (s.length >= 6 && /^[A-Z]+$/.test(s) && FIAT.has(s.slice(-3))) return { unit: s.slice(-3), size: 1 };
  return { unit: "points", size: 1 };
}
export type SymbolBuffers = Record<string, { entry: number; sl: number }>;
/** Per-ticker entry and stop buffers converted from their natural unit to price. */
export function symbolPads(symbol: string, on: boolean, buffers: SymbolBuffers) {
  const b = on ? buffers[symbol] : undefined, size = bufferUnit(symbol).size;
  return { entryPad: Math.max(0, b?.entry ?? 0) * size, slPad: Math.max(0, b?.sl ?? 0) * size };
}

export type VolumeMode = "gt" | "gte" | "lt" | "any";
export const VOLUME_LABEL: Record<VolumeMode, string> = { gt: "> legin", gte: "≥ legin", lt: "< legin", any: "any" };
const volumeOk = (mode: VolumeMode, out: number, legin: number) =>
  mode === "any" ? true : mode === "gt" ? out > legin : mode === "gte" ? out >= legin : out < legin;

/** Trading options; mirrored by the cfg keys in vps/app/patterns.py. */
export type LblOptions = {
  leginSize?: number;      // legin ≥ N× each boring candle
  legoutSize?: number;     // cumulative legout ≥ N× legin
  legoutVolume?: VolumeMode;
  slSpread?: boolean;      // add live spread to the stop
  spread?: number;         // ask − bid, price units
  slBufferOn?: boolean;    // add custom buffer to the stop
  slBufferPct?: number;    // % of the zone border price
  entrySpread?: boolean;   // move the limit entry toward the market by the live spread
  entryPad?: number;       // per-ticker entry buffer, price units (moves the limit toward the market)
  slPad?: number;          // per-ticker stop buffer, price units
  legoutRule?: boolean;    // legout #2/#3 open at or beyond the previous close and never touch the entry edge (default on)
  freshZone?: boolean;     // reject zones price already traded in during the FRESH_LOOKBACK candles before the legin (default on)
};

export type Rejection = {
  reason: string; boringCount: number; legoutCount: number; leginTime: number; time: number; endIndex: number;
  trLegin: number; atrLegin: number;
};

/** Full Legin–Boring–Legout evaluation for a legin at index i.
 *  null = no legin + boring candidate; otherwise a passed signal or a rejection with its reason. */
export function evaluateAt(candles: Candle[], i: number, rrMultiple = 2, period = 14, opts: LblOptions = {}) {
  const legin = candles[i];
  if (!legin || i < 1) return null;
  const leginSize = opts.leginSize ?? 2, legoutSize = opts.legoutSize ?? 2, volMode = opts.legoutVolume ?? "gt";
  const atrs = atrSeries(candles, period, Math.min(candles.length - 1, i + MAX_BORING + MAX_LEGOUT + 1));
  const trIn = trueRange(legin, candles[i - 1]!), atrIn = atrs[i]!;
  if (!(trIn > atrIn) || bodyRatio(legin) < MIN_BODY_RATIO) return null;
  const sizeIn = candleSize(legin);
  let n = 0;
  while (candles[i + n + 1] && bodyRatio(candles[i + n + 1]!) < BORING_MAX_BODY) n++;
  if (n === 0) return null;
  const fail = (reason: string, endIndex: number, legoutCount = 0) => ({ ok: false as const, rejection: {
    reason, boringCount: Math.min(n, MAX_BORING), legoutCount, leginTime: legin.t, time: candles[endIndex]!.t, endIndex, trLegin: trIn, atrLegin: atrIn } });
  if (!candles[i + n + 1]) return null; // base still forming
  if (n > MAX_BORING) return fail(`${n} boring candles (max ${MAX_BORING})`, i + MAX_BORING + 1);
  let zoneH = -Infinity, zoneL = Infinity;
  for (let k = 1; k <= n; k++) {
    const bi = i + k, b = candles[bi]!;
    const tr = trueRange(b, candles[bi - 1]!), atr = atrs[bi]!;
    if (!(tr < atr)) return fail(`Boring #${k} TR ${tr.toFixed(5)} ≥ ATR ${atr.toFixed(5)}`, bi);
    if (!(legin.v > b.v)) return fail(`Boring #${k} volume not below legin volume`, bi);
    if (sizeIn < leginSize * candleSize(b)) return fail(`Legin size not ${leginSize}× boring #${k} size`, bi);
    zoneH = Math.max(zoneH, b.h); zoneL = Math.min(zoneL, b.l);
  }
  const start = i + n + 1;
  if (!Number.isFinite(zoneH) || !Number.isFinite(zoneL) || zoneH <= zoneL)
    return fail("Boring zone has zero or invalid wick-to-wick size", start);
  const inUp = legin.c > legin.o, pre = candles[i - 1]!;
  if (inUp ? !(pre.c > pre.o) : !(pre.c < pre.o)) return fail("Pre-legin candle does not match legin direction", start);
  if (opts.freshZone ?? true) for (let k = Math.max(0, i - FRESH_LOOKBACK); k < i; k++) {
    const p = candles[k]!;
    if (p.h >= zoneL && p.l <= zoneH) return fail(`Fresh zone filter: price already traded in this zone ${i - k} candle(s) before the legin`, start);
  }
  const legoutRule = opts.legoutRule ?? true;
  const up = candles[start]!.c > candles[start]!.o;
  let total = 0;
  for (let k = 1; k <= MAX_LEGOUT; k++) {
    const oi = start + k - 1, out = candles[oi];
    if (!out) return null; // legout still forming
    if (k > 1) {
      const prev = candles[oi - 1]!;
      if ((out.c > out.o) !== up)
        return fail(`Legout size ${total.toFixed(5)} < ${legoutSize}× legin ${sizeIn.toFixed(5)} (legout #${k} not a continuation)`, oi, k - 1);
      if (legoutRule && (up ? out.o < prev.c : out.o > prev.c))
        return fail(`Legout #${k} opened ${up ? "below" : "above"} legout #${k - 1} close`, oi, k);
      if (legoutRule && (up ? out.l <= zoneH : out.h >= zoneL))
        return fail(`Legout #${k} wick touched boring ${up ? "high" : "low"}`, oi, k);
    }
    if (up ? out.l <= zoneL : out.h >= zoneH) return fail(`Legout #${k} breached base zone boundary`, oi, k);
    const tr = trueRange(out, candles[oi - 1]!), atr = atrs[oi]!;
    if (!(tr > atr)) return fail(`Legout #${k} TR ${tr.toFixed(5)} < ATR ${atr.toFixed(5)}`, oi, k);
    if (bodyRatio(out) < MIN_BODY_RATIO) return fail(`Legout #${k} body ${(bodyRatio(out) * 100).toFixed(1)}% < 60.0%`, oi, k);
    if (!volumeOk(volMode, out.v, legin.v)) return fail(`Legout #${k} volume not ${VOLUME_LABEL[volMode]} volume`, oi, k);
    total += candleSize(out);
    if (total >= legoutSize * sizeIn) {
      const type: PatternType = up ? (inUp ? "RBR" : "DBR") : inUp ? "RBD" : "DBD";
      return { ok: true as const, signal: { ...orderLevels(type, zoneH, zoneL, rrMultiple, opts), type, boringHigh: zoneH, boringLow: zoneL, boringCount: n,
        bodyRatioLegin: bodyRatio(legin), bodyRatioLegout: bodyRatio(candles[start]!), legoutIndex: k as 1 | 2 | 3, time: out.t, endIndex: oi } };
    }
  }
  return fail(`Legout size ${total.toFixed(5)} < ${legoutSize}× legin ${sizeIn.toFixed(5)} after ${MAX_LEGOUT} candles`, start + MAX_LEGOUT - 1, MAX_LEGOUT);
}

export function detectAt(candles: Candle[], i: number, rrMultiple = 2, period = 14, opts: LblOptions = {}) {
  const r = evaluateAt(candles, i, rrMultiple, period, opts);
  return r?.ok ? r.signal : null;
}

/** Rejections decided on the newest candle (so each is reported once as candles arrive). */
export function rejectionsLatest(candles: Candle[], rrMultiple = 2, period = 14, opts: LblOptions = {}): Rejection[] {
  const last = candles.length - 1, out: Rejection[] = [];
  for (let i = last - 1; i >= Math.max(1, last - MAX_BORING - MAX_LEGOUT - 1); i--) {
    const r = evaluateAt(candles, i, rrMultiple, period, opts);
    if (r && !r.ok && r.rejection.endIndex === last) out.push(r.rejection);
  }
  return out;
}

/** Entry = zone border, optionally moved toward the market by the live spread and a per-ticker buffer.
 *  Stop = opposite border, optionally padded by spread, a % of that border price and a per-ticker buffer.
 *  Take profit = entry ± rrMultiple × risk, where risk includes every padding. */
export function orderLevels(type: PatternType, boringHigh: number, boringLow: number, rrMultiple = 2, opts: LblOptions = {}) {
  const bull = type === "RBR" || type === "DBR";
  const spread = Math.max(0, opts.spread ?? 0);
  const entryPad = (opts.entrySpread ? spread : 0) + Math.max(0, opts.entryPad ?? 0);
  const limit = bull ? boringHigh + entryPad : boringLow - entryPad;
  const border = bull ? boringLow : boringHigh;
  const pad = (opts.slSpread ? spread : 0) + (opts.slBufferOn ? Math.abs(border) * Math.max(0, opts.slBufferPct ?? 0) / 100 : 0) + Math.max(0, opts.slPad ?? 0);
  const sl = bull ? border - pad : border + pad;
  const risk = Math.abs(limit - sl);
  const tp = bull ? limit + risk * rrMultiple : limit - risk * rrMultiple;
  return { side: (bull ? "BUY" : "SELL") as "BUY" | "SELL", limit, sl, tp, rr: rrMultiple };
}

/** Scan the most recent candles; returns the latest completed pattern if any. */
export function scanLatest(candles: Candle[], rrMultiple = 2, period = 14, opts: LblOptions = {}) {
  for (let i = candles.length - 3; i >= Math.max(1, candles.length - 10); i--) {
    const r = detectAt(candles, i, rrMultiple, period, opts);
    if (r) return r;
  }
  return null;
}

/** Take-profit multiple of risk: one for timeframes under 5 minutes, another for 5 minutes and up. */
export const tpMultipleFor = (tfSeconds: number, fast: number, slow: number) => (tfSeconds < 300 ? fast : slow);
