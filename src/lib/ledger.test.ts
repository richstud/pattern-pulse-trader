import { describe, expect, it } from "vitest";
import { istTime, utcTime, ledgerSummary, ledgerCsv, tradeResult, toCsv } from "./ledger";
import type { DisplaySignal } from "./vps-feed";

const base: DisplaySignal = { id: "1", symbol: "XAUUSD", tf: "1 MIN", type: "DBR", side: "BUY", boringHigh: 105, boringLow: 103, limit: 105, sl: 103, tp: 109, rr: 2, time: Date.parse("2026-12-22T15:24:05Z"), status: "CLOSED" };

describe("trade ledger", () => {
  it("shows the same moment in IST (UTC+5:30) and UTC", () => {
    expect(utcTime(base.time)).toBe("22 Dec 2026, 15:24:05");
    expect(istTime(base.time)).toBe("22 Dec 2026, 20:54:05");
    expect(istTime(null)).toBe("");
  });
  it("totals realised PnL and win rate over closed trades only", () => {
    const rows: DisplaySignal[] = [
      { ...base, pnl: 40, exitAt: base.time, exitReason: "TP hit" },
      { ...base, id: "2", pnl: -20, exitAt: base.time, exitReason: "SL hit" },
      { ...base, id: "3", pnl: 10, exitAt: base.time, exitReason: "TP hit" },
      { ...base, id: "4", status: "FILLED" }, { ...base, id: "5", status: "ACCEPTED" }, { ...base, id: "6", status: "CANCELLED", note: "Expired: not filled within 6 candles" },
    ];
    expect(ledgerSummary(rows)).toMatchObject({ total: 6, closed: 3, wins: 2, losses: 1, net: 30, tp: 2, sl: 1, open: 1, waiting: 1, unfilled: 1 });
    expect(ledgerSummary(rows).winRate).toBeCloseTo(66.67, 1);
    expect(tradeResult(rows[5]!)).toBe("Expired (not filled)");
    expect(tradeResult(rows[0]!)).toBe("TP hit");
  });
  it("exports one line per trade with both time zones", () => {
    const lines = ledgerCsv([{ ...base, pnl: 40, exitAt: base.time, exitPrice: 109, exitReason: "TP hit", note: "a, b" }]).split("\r\n");
    expect(lines).toHaveLength(2);
    expect(lines[1]).toContain('"22 Dec 2026, 20:54:05","22 Dec 2026, 15:24:05",XAUUSD');
    expect(lines[1]).toContain('TP hit'); expect(lines[1]).toContain('"a, b"');
    expect(toCsv(["x"], [["=1+1"]])).toBe("x\r\n'=1+1");
  });
  it("keeps partial exits Open until final close and syncs lagged fills as Open", () => {
    const partial: DisplaySignal = { ...base, id: "7", status: "PARTIALLY_FILLED", filledAt: base.time, exitAt: base.time + 1000, exitReason: "Closed manually", pnl: 15 };
    const laggedFill: DisplaySignal = { ...base, id: "8", status: "ACCEPTED", filledAt: base.time, fillPrice: 105 };
    const finalClose: DisplaySignal = { ...partial, id: "9", status: "CLOSED", exitReason: "TP hit", pnl: 40 };
    expect(tradeResult(partial)).toBe("Open (partial exit)");
    expect(tradeResult(laggedFill)).toBe("Open");
    expect(tradeResult(finalClose)).toBe("TP hit");
    expect(ledgerSummary([partial, laggedFill, finalClose])).toMatchObject({ total: 3, closed: 1, open: 2, waiting: 0, wins: 1, losses: 0, net: 40, tp: 1, sl: 0 });
    expect(ledgerCsv([partial])).toContain("Open (partial exit)");
  });
});
