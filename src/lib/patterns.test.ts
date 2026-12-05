import { describe, it, expect } from "vitest";
import { detectAt, evaluateAt, rejectionsLatest, orderLevels, atrAt, tpMultipleFor, type Candle } from "./patterns";

const flat = (n: number): Candle[] => Array.from({ length: n }, (_, i) => ({ t: i, o: 100, h: 101, l: 99, c: 100.2, v: 100 }));
const build = (leginUp: boolean, outUp: boolean, outVol = 400) => {
  const c = flat(20);
  if (!leginUp) c[19] = { ...c[19]!, c: 99.8 };
  c.push(leginUp ? { t: 20, o: 100, h: 104.2, l: 99.8, c: 104, v: 200 } : { t: 20, o: 100, h: 100.2, l: 95.8, c: 96, v: 200 });
  const b = c[20]!.c;
  c.push({ t: 21, o: b, h: b + 1, l: b - 1, c: b + 0.2, v: 120 });
  c.push(outUp ? { t: 22, o: b, h: b + 9.2, l: b - 0.2, c: b + 9, v: outVol } : { t: 22, o: b, h: b + 0.2, l: b - 9.2, c: b - 9, v: outVol });
  return c;
};

describe("Legin-Boring-Legout", () => {
  it("rejects a zero-range boring zone instead of producing equal entry, SL and TP", () => {
    const c = build(true, true);
    c[21] = { t: 21, o: 104, h: 104, l: 104, c: 104, v: 120 };
    const r = evaluateAt(c, 20);
    expect(r?.ok).toBe(false);
    if (!r || r.ok) throw new Error("Expected a rejected zero-range base");
    expect(r.rejection.reason).toContain("zero or invalid");
    expect(detectAt(c, 20)).toBeNull();
  });
  it("detects Rally-Base-Rally as BUY with limit=boring high, SL=boring low", () => {
    const r = detectAt(build(true, true), 20)!;
    expect(r.type).toBe("RBR");
    expect(r.side).toBe("BUY");
    expect(r.limit).toBe(105); expect(r.sl).toBe(103);
  });
  it("detects Drop-Base-Drop as SELL with limit=boring low, SL=boring high", () => {
    const r = detectAt(build(false, false), 20)!;
    expect(r.type).toBe("DBD");
    expect(r.limit).toBe(95); expect(r.sl).toBe(97);
  });
  it("detects DBR and RBD", () => {
    expect(detectAt(build(false, true), 20)!.type).toBe("DBR");
    expect(detectAt(build(true, false), 20)!.type).toBe("RBD");
  });
  it("rejects when legout volume is not above legin volume", () => {
    expect(detectAt(build(true, true, 150), 20)).toBeNull();
  });
  it("rejects legin with wick over 40%", () => {
    const c = build(true, true);
    c[20] = { ...c[20]!, h: 108 };
    expect(detectAt(c, 20)).toBeNull();
  });
  it("order levels for bearish", () => {
    expect(orderLevels("RBD", 10, 8, 2)).toMatchObject({ side: "SELL", limit: 8, sl: 10, tp: 4 });
  });
});

describe("multi-candle base and ATR period", () => {
  it("accepts a 2-candle base and uses its combined high/low", () => {
    const c = flat(20);
    c.push({ t: 20, o: 100, h: 104.2, l: 99.8, c: 104, v: 200 });
    c.push({ t: 21, o: 104, h: 105, l: 103, c: 104.2, v: 120 });
    c.push({ t: 22, o: 104, h: 104.6, l: 102.6, c: 103.8, v: 110 });
    c.push({ t: 23, o: 104, h: 113.2, l: 103.8, c: 113, v: 400 });
    const r = detectAt(c, 20)!;
    expect(r.boringCount).toBe(2);
    expect(r.limit).toBe(105);
    expect(r.sl).toBe(102.6);
  });
  it("rejects a 4-candle base", () => {
    const c = flat(20);
    c.push({ t: 20, o: 100, h: 104.2, l: 99.8, c: 104, v: 200 });
    for (let k = 0; k < 4; k++) c.push({ t: 21 + k, o: 104, h: 104.8, l: 103.4, c: 104.1, v: 110 });
    c.push({ t: 25, o: 104, h: 113.2, l: 103.8, c: 113, v: 400 });
    expect(detectAt(c, 20)).toBeNull();
  });
  it("ATR period changes the result", () => {
    const c = flat(120).map((x, i) => (i < 100 ? { ...x, h: 106, l: 94 } : x));
    const legin = { t: 120, o: 100, h: 104.2, l: 99.8, c: 104, v: 200 };
    c.push(legin, { t: 121, o: 104, h: 105, l: 103, c: 104.2, v: 120 }, { t: 122, o: 104, h: 113.2, l: 103.8, c: 113, v: 400 });
    expect(detectAt(c, 120, 2, 14)).not.toBeNull();
    expect(detectAt(c, 120, 2, 100)).toBeNull();
  });
});

describe("multi-candle legout and rejection reasons", () => {
  const head = () => {
    const c = flat(20);
    c.push({ t: 20, o: 100, h: 104.2, l: 99.8, c: 104, v: 200 }, { t: 21, o: 104, h: 105, l: 103, c: 104.2, v: 120 });
    return c;
  };
  const out1 = { t: 22, o: 104, h: 109, l: 103.8, c: 108.8, v: 400 };
  it("reaches 2× legin size over two legout candles", () => {
    const c = [...head(), out1, { t: 23, o: 108.8, h: 113, l: 108.7, c: 112.9, v: 400 }];
    const r = evaluateAt(c, 20)!;
    expect(r.ok && r.signal.legoutIndex).toBe(2);
  });
  it("rejects when any legout candle has TR < ATR", () => {
    const c = [...head(), out1, { t: 23, o: 108.8, h: 110, l: 108.7, c: 109.9, v: 400 }];
    const r = evaluateAt(c, 20)!;
    expect(!r.ok && r.rejection.reason).toMatch(/^Legout #2 TR/);
  });
  it("rejects when any boring candle has TR > ATR", () => {
    const c = head();
    c.push({ t: 22, o: 104, h: 106.5, l: 102, c: 104.1, v: 110 }, { t: 23, o: 104, h: 113.2, l: 103.8, c: 113, v: 400 });
    const r = evaluateAt(c, 20)!;
    expect(!r.ok && r.rejection.reason).toMatch(/^Boring #2 TR/);
  });
  it("reports a rejection once, on the candle that decides it", () => {
    const c = [...head(), out1, { t: 23, o: 108.8, h: 110, l: 108.7, c: 109.9, v: 400 }];
    expect(rejectionsLatest(c)).toHaveLength(1);
    expect(rejectionsLatest(c.slice(0, -1))).toHaveLength(0);
  });
});

describe("TradingView ATR, pre-legin, zone breach and stop buffer", () => {
  it("ATR is Wilder RMA seeded by SMA, like ta.atr", () => {
    const c: Candle[] = [2, 4, 6, 8].map((r, i) => ({ t: i, o: 100, h: 100 + r / 2, l: 100 - r / 2, c: 100, v: 1 }));
    expect(atrAt(c, 1, 3)).toBeNaN();
    expect(atrAt(c, 2, 3)).toBeCloseTo(4);           // (2+4+6)/3
    expect(atrAt(c, 3, 3)).toBeCloseTo((4 * 2 + 8) / 3);
  });
  it("rejects when the candle before legin has the opposite colour", () => {
    const c = build(true, true);
    c[19] = { ...c[19]!, c: 99.8 };
    const r = evaluateAt(c, 20)!;
    expect(!r.ok && r.rejection.reason).toBe("Pre-legin candle does not match legin direction");
  });
  it("rejects a BUY when a legout candle touches the zone low", () => {
    const c = build(true, true);
    c[22] = { ...c[22]!, l: 103 };
    const r = evaluateAt(c, 20)!;
    expect(!r.ok && r.rejection.reason).toBe("Legout #1 breached base zone boundary");
  });
  it("stop sits on the zone edge when spread and buffer are off", () => {
    expect(orderLevels("RBR", 105, 100, 2, { spread: 1, slSpread: false, slBufferOn: false })).toMatchObject({ limit: 105, sl: 100, tp: 115 });
  });
  it("buffer is a % of the border price and TP stays a multiple of the wider risk", () => {
    const buy = orderLevels("RBR", 105, 100, 2, { slBufferOn: true, slBufferPct: 1, slSpread: true, spread: 0.5 });
    expect(buy.sl).toBeCloseTo(98.5); expect(buy.tp).toBeCloseTo(118);
    const sell = orderLevels("RBD", 100, 95, 3, { slBufferOn: true, slBufferPct: 1 });
    expect(sell.sl).toBeCloseTo(101); expect(sell.tp).toBeCloseTo(77);
  });
  it("TP multiple depends on timeframe: under 5 min vs 5 min and up", () => {
    expect(tpMultipleFor(60, 1.5, 3)).toBe(1.5);
    expect(tpMultipleFor(300, 1.5, 3)).toBe(3);
  });
  it("legout volume rule can be relaxed", () => {
    expect(detectAt(build(true, true, 150), 20, 2, 14, { legoutVolume: "any" })).not.toBeNull();
  });
});
