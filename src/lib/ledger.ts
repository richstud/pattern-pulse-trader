import type { DisplayRejection, DisplaySignal } from "./vps-feed";

/** History windows offered in the Trade Ledger and Detected Trades tabs. */
export const RANGES = [{ days: 1, label: "Last 24 hours" }, { days: 7, label: "Last 7 days" }, { days: 30, label: "Last 30 days" }] as const;

const clock = (timeZone: string) => new Intl.DateTimeFormat("en-GB", { timeZone, day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });
const IST = clock("Asia/Kolkata"), UTC = clock("UTC");
/** "22 Dec 2026, 20:54:05" in India time (UTC+5:30); empty when there is no time yet. */
export const istTime = (t?: number | null) => (t ? IST.format(t) : "");
export const utcTime = (t?: number | null) => (t ? UTC.format(t) : "");

/** Shared lifecycle state so the Result column, CSV export and summary counts never disagree. */
export function tradeState(s: DisplaySignal): "closed" | "open" | "waiting" | "unfilled" | "other" {
  if (s.status === "CLOSED") return "closed";
  if (s.status === "FILLED" || s.status === "PARTIALLY_FILLED" || (s.status === "ACCEPTED" && Boolean(s.filledAt))) return "open";
  if (s.status === "ACCEPTED" || s.status === "PLACED") return "waiting";
  if (s.status === "CANCELLED" || s.status === "EXPIRED") return "unfilled";
  return "other";
}

/** One plain word for where a trade stands: how it ended, or what it is waiting for. */
export function tradeResult(s: DisplaySignal): string {
  const state = tradeState(s);
  if (state === "closed") return s.exitReason || "Closed";
  if (state === "open") return s.status === "PARTIALLY_FILLED" && s.exitAt ? "Open (partial exit)" : "Open";
  switch (s.status) {
    case "ACCEPTED": case "PLACED": return "Waiting for fill";
    case "CANCELLED": return s.note?.startsWith("Expired") ? "Expired (not filled)" : "Cancelled";
    case "EXPIRED": return "Expired (not filled)";
    case "REJECTED": return "Rejected";
    case "DETECTED": return "Signal only";
    case "UNKNOWN": return "Check cTrader";
    default: return "Pending";
  }
}

/** Totals over fully closed trades. Partial exits stay Open and do not count toward closed trades or win rate. */
export function ledgerSummary(signals: DisplaySignal[]) {
  let net = 0, wins = 0, losses = 0, closed = 0, open = 0, waiting = 0, unfilled = 0, tp = 0, sl = 0;
  for (const s of signals) {
    const state = tradeState(s);
    if (state === "closed") {
      closed += 1;
      if (s.pnl !== null && s.pnl !== undefined) {
        net += s.pnl;
        if (s.pnl > 0) wins += 1; else if (s.pnl < 0) losses += 1;
      }
      if (s.exitReason === "TP hit") tp += 1; else if (s.exitReason === "SL hit") sl += 1;
    } else if (state === "open") open += 1;
    else if (state === "waiting") waiting += 1;
    else if (state === "unfilled") unfilled += 1;
  }
  return { total: signals.length, closed, wins, losses, winRate: wins + losses ? (wins / (wins + losses)) * 100 : null, net, open, waiting, unfilled, tp, sl };
}

const cell = (v: string | number | null | undefined) => {
  if (v === null || v === undefined) return "";
  const text = typeof v === "number" ? String(v) : /^[=+@]/.test(v) ? `'${v}` : v; // keep spreadsheets from running broker text as a formula
  return /[",\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
};
export const toCsv = (header: string[], rows: (string | number | null | undefined)[][]) =>
  [header, ...rows].map((r) => r.map(cell).join(",")).join("\r\n");

export const LEDGER_COLUMNS = ["Signal time (IST)", "Signal time (UTC)", "Symbol", "Timeframe", "Pattern", "Side", "Limit entry", "Stop loss", "Take profit", "R:R",
  "Status", "Result", "Broker order", "Fill time (IST)", "Fill time (UTC)", "Fill price", "Exit time (IST)", "Exit time (UTC)", "Exit price", "PnL", "Note"];
export const ledgerCsv = (signals: DisplaySignal[]) => toCsv(LEDGER_COLUMNS, signals.map((s) => [
  istTime(s.time), utcTime(s.time), s.symbol, s.tf, s.type, s.side, s.limit, s.sl, s.tp, s.rr, s.status, tradeResult(s), s.orderId,
  istTime(s.filledAt), utcTime(s.filledAt), s.fillPrice, istTime(s.exitAt), utcTime(s.exitAt), s.exitPrice, s.pnl, s.note]));

export const rejectionsCsv = (rows: DisplayRejection[]) => toCsv(
  ["Time (IST)", "Time (UTC)", "Symbol", "Timeframe", "Boring candles", "Legout candles", "Legin TR", "Legin ATR", "Why it failed"],
  rows.map((r) => [istTime(r.time), utcTime(r.time), r.symbol, r.tf, r.boringCount, r.legoutCount, r.trLegin, r.atrLegin, r.reason]));

export function downloadCsv(name: string, csv: string) {
  const url = URL.createObjectURL(new Blob(["\ufeff" + csv], { type: "text/csv;charset=utf-8" }));
  const a = document.createElement("a");
  a.href = url; a.download = name; a.click();
  URL.revokeObjectURL(url);
}
