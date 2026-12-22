import { useEffect, useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { digits } from "@/lib/mock-feed";
import { readHistory, HISTORY_DAYS, type DisplayRejection, type DisplaySignal } from "@/lib/vps-feed";
import type { VpsConnection } from "@/lib/vps-connection";
import { RANGES, istTime, utcTime, tradeResult, ledgerSummary, ledgerCsv, rejectionsCsv, downloadCsv } from "@/lib/ledger";

const PAGE = 100;
type Kind = "signals" | "rejections";
type Row<K extends Kind> = K extends "signals" ? DisplaySignal : DisplayRejection;

/** Loads one history window from the VPS when the tab opens, the range changes or Refresh is pressed. */
function useHistory<K extends Kind>(kind: K, connection: VpsConnection | null, fallback: Row<K>[]) {
  const [days, setDays] = useState<number>(1);
  const [rows, setRows] = useState<Row<K>[] | null>(null);
  const [state, setState] = useState<{ loading: boolean; error: string; complete: boolean; at: number | null }>({ loading: false, error: "", complete: true, at: null });
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!connection) { setRows(null); return; }
    const request = new AbortController();
    const timeout = setTimeout(() => request.abort(), 60_000);
    setState((s) => ({ ...s, loading: true, error: "" }));
    const load = kind === "signals" ? readHistory(connection.url, connection.key, "signals", days, request.signal) : readHistory(connection.url, connection.key, "rejections", days, request.signal);
    load.then((r) => { setRows(r.rows as Row<K>[]); setState({ loading: false, error: "", complete: r.complete, at: Date.now() }); })
      .catch((e: unknown) => { if (!request.signal.aborted || e instanceof Error && e.name !== "AbortError") setState((s) => ({ ...s, loading: false, error: e instanceof Error && e.name !== "AbortError" ? e.message : "The VPS took too long to answer. Press Refresh." })); })
      .finally(() => clearTimeout(timeout));
    return () => { clearTimeout(timeout); request.abort(); };
  }, [kind, connection, days, tick]);
  return { days, setDays, rows: connection ? rows ?? [] : fallback, ...state, live: !!connection, reload: () => setTick((v) => v + 1) };
}

function Toolbar({ h, symbols, symbol, onSymbol, count, onExport }: { h: ReturnType<typeof useHistory>; symbols: string[]; symbol: string; onSymbol: (s: string) => void; count: number; onExport: () => void }) {
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        {h.live && RANGES.map((r) => <Button key={r.days} size="sm" variant={h.days === r.days ? "default" : "outline"} onClick={() => h.setDays(r.days)}>{r.label}</Button>)}
        {h.live && <Button size="sm" variant="outline" onClick={h.reload} disabled={h.loading}>{h.loading ? "Loading…" : "Refresh"}</Button>}
        <Button size="sm" variant="secondary" onClick={onExport} disabled={!count}>Download CSV ({count})</Button>
      </div>
      {symbols.length > 1 && <div className="flex flex-wrap gap-1.5">
        {["", ...symbols].map((s) => <Button key={s || "all"} size="sm" variant={symbol === s ? "default" : "outline"} className="font-mono text-xs" onClick={() => onSymbol(s)}>{s || "All tickers"}</Button>)}
      </div>}
      <p className="text-xs text-muted-foreground">{h.live ? `The VPS keeps ${HISTORY_DAYS} days of history. Times are shown in IST (UTC+5:30) and UTC.${h.at ? ` Loaded ${new Date(h.at).toLocaleTimeString()}.` : ""}` : "Simulated data from this browser session. Connect the VPS for the 30-day history."}</p>
      {h.live && !h.complete && <p role="status" className="text-sm text-bear">Your VPS is on an older version: only its latest rows are shown and fill/exit details are missing. Update the VPS to get the full 30 days.</p>}
      {h.error && <p role="alert" className="text-sm text-bear">{h.error}</p>}
    </div>
  );
}

function Pager({ page, pages, onPage }: { page: number; pages: number; onPage: (p: number) => void }) {
  if (pages <= 1) return null;
  return (
    <div className="flex items-center gap-3 font-mono text-xs">
      <Button size="sm" variant="outline" disabled={page === 0} onClick={() => onPage(page - 1)}>Previous</Button>
      <span>Page {page + 1} of {pages}</span>
      <Button size="sm" variant="outline" disabled={page >= pages - 1} onClick={() => onPage(page + 1)}>Next</Button>
    </div>
  );
}

function useFiltered<T extends { symbol: string }>(rows: T[]) {
  const [symbol, setSymbol] = useState("");
  const [page, setPage] = useState(0);
  const symbols = useMemo(() => [...new Set(rows.map((r) => r.symbol))].sort(), [rows]);
  const shown = useMemo(() => (symbol && symbols.includes(symbol) ? rows.filter((r) => r.symbol === symbol) : rows), [rows, symbol, symbols]);
  const pages = Math.max(1, Math.ceil(shown.length / PAGE)), current = Math.min(page, pages - 1);
  return { symbol, symbols, shown, pages, page: current, slice: shown.slice(current * PAGE, current * PAGE + PAGE), setSymbol: (s: string) => { setSymbol(s); setPage(0); }, setPage };
}

const money = (v: number) => `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(2)}`;
const Stamp = ({ t }: { t?: number | null | undefined }) => t ? <><div className="whitespace-nowrap">{istTime(t)} <span className="text-muted-foreground">IST</span></div><div className="whitespace-nowrap text-muted-foreground">{utcTime(t)} UTC</div></> : <>—</>;

/** One sheet per trade: signal, order, fill, exit, TP/SL result and realised PnL. */
export function TradeLedger({ connection, fallback }: { connection: VpsConnection | null; fallback: DisplaySignal[] }) {
  const h = useHistory("signals", connection, fallback);
  const f = useFiltered(h.rows);
  const sum = useMemo(() => ledgerSummary(f.shown), [f.shown]);
  const cards: [string, string, string?][] = [
    ["Net PnL (closed)", sum.closed ? money(sum.net) : "0.00", sum.net >= 0 ? "text-bull" : "text-bear"],
    ["Win rate", sum.winRate === null ? "—" : `${sum.winRate.toFixed(0)}%`],
    ["Closed trades", `${sum.closed}`], ["TP hit / SL hit", `${sum.tp} / ${sum.sl}`],
    ["Open now", `${sum.open}`], ["Waiting for fill", `${sum.waiting}`], ["Cancelled / expired", `${sum.unfilled}`], ["Signals", `${sum.total}`],
  ];
  return (
    <div className="space-y-4">
      <Toolbar h={h} symbols={f.symbols} symbol={f.symbol} onSymbol={f.setSymbol} count={f.shown.length} onExport={() => downloadCsv(`trade-ledger-${h.days}d.csv`, ledgerCsv(f.shown))} />
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-8">
        {cards.map(([label, value, tone]) => <div key={label} className="rounded-md border border-border bg-card p-3"><p className="text-xs text-muted-foreground">{label}</p><p data-testid={`ledger-${label}`} className={`font-mono text-lg font-semibold ${tone ?? ""}`}>{value}</p></div>)}
      </div>
      <p className="text-xs text-muted-foreground">PnL is the realised result reported by the broker when the trade closed, in your account currency, including swap and commission. Trades placed before this version have no fill or exit details.</p>
      {!f.shown.length ? <p className="rounded-md border border-dashed border-border p-6 text-center text-sm text-muted-foreground">{h.loading ? "Loading trades…" : "No trades in this period."}</p> :
      <div className="overflow-x-auto rounded-md border border-border">
        <table className="w-full font-mono text-xs">
          <thead className="bg-card text-muted-foreground"><tr>{["SIGNAL TIME", "SYMBOL", "TF", "PATTERN", "SIDE", "LIMIT", "SL", "TP", "STATUS", "FILLED", "FILL PRICE", "EXIT", "EXIT PRICE", "RESULT", "PnL"].map((c) => <th key={c} className="px-3 py-2 text-left">{c}</th>)}</tr></thead>
          <tbody>
            {f.slice.map((s) => { const d = digits(s.symbol), result = tradeResult(s); return (
              <tr key={s.id} className="border-t border-border align-top">
                <td className="px-3 py-2"><Stamp t={s.time} /></td>
                <td className="px-3 py-2 font-semibold">{s.symbol}</td>
                <td className="whitespace-nowrap px-3 py-2">{s.tf}</td>
                <td className="px-3 py-2">{s.type}</td>
                <td className={`px-3 py-2 font-semibold ${s.side === "BUY" ? "text-bull" : "text-bear"}`}>{s.side}</td>
                <td className="px-3 py-2 text-primary">{s.limit.toFixed(d)}</td>
                <td className="px-3 py-2 text-bear">{s.sl.toFixed(d)}</td>
                <td className="px-3 py-2 text-bull">{s.tp.toFixed(d)}</td>
                <td className="px-3 py-2"><Badge variant="secondary">{s.status}</Badge>{s.orderId && <div className="mt-1 text-muted-foreground">#{s.orderId}</div>}{s.note && <div className="mt-1 max-w-56 whitespace-normal text-muted-foreground">{s.note}</div>}</td>
                <td className="px-3 py-2"><Stamp t={s.filledAt} /></td>
                <td className="px-3 py-2">{s.fillPrice?.toFixed(d) ?? "—"}</td>
                <td className="px-3 py-2"><Stamp t={s.exitAt} /></td>
                <td className="px-3 py-2">{s.exitPrice?.toFixed(d) ?? "—"}</td>
                <td className={`whitespace-nowrap px-3 py-2 font-semibold ${result === "TP hit" ? "text-bull" : result === "SL hit" ? "text-bear" : ""}`}>{result}</td>
                <td className={`px-3 py-2 font-semibold ${s.pnl == null ? "text-muted-foreground" : s.pnl >= 0 ? "text-bull" : "text-bear"}`}>{s.pnl == null ? "—" : money(s.pnl)}</td>
              </tr>); })}
          </tbody>
        </table>
      </div>}
      <Pager page={f.page} pages={f.pages} onPage={f.setPage} />
    </div>
  );
}

/** Setups where a Legin and Boring candle were found but a later rule failed. */
export function DetectedHistory({ connection, fallback }: { connection: VpsConnection | null; fallback: DisplayRejection[] }) {
  const h = useHistory("rejections", connection, fallback);
  const f = useFiltered(h.rows);
  return (
    <div className="space-y-4">
      <p className="text-sm text-muted-foreground">Setups where a Legin and Boring candle were found but a rule failed, so no order was placed.</p>
      <Toolbar h={h} symbols={f.symbols} symbol={f.symbol} onSymbol={f.setSymbol} count={f.shown.length} onExport={() => downloadCsv(`detected-trades-${h.days}d.csv`, rejectionsCsv(f.shown))} />
      {!f.shown.length ? <p className="rounded-md border border-dashed border-border p-6 text-center text-sm text-muted-foreground">{h.loading ? "Loading failed setups…" : "No failed setups in this period."}</p> :
      <div className="overflow-x-auto rounded-md border border-border">
        <table className="w-full font-mono text-xs">
          <thead className="bg-card text-muted-foreground"><tr>{["TIME", "SYMBOL", "TF", "BORING", "LEGOUT", "LEGIN TR", "LEGIN ATR", "STATUS", "WHY IT FAILED"].map((c) => <th key={c} className="px-3 py-2 text-left">{c}</th>)}</tr></thead>
          <tbody>
            {f.slice.map((r) => { const d = digits(r.symbol); return (
              <tr key={r.id} className="border-t border-border align-top">
                <td className="px-3 py-2"><Stamp t={r.time} /></td>
                <td className="px-3 py-2 font-semibold">{r.symbol}</td>
                <td className="whitespace-nowrap px-3 py-2">{r.tf}</td>
                <td className="px-3 py-2">{r.boringCount}</td>
                <td className="px-3 py-2">{r.legoutCount}</td>
                <td className="px-3 py-2">{r.trLegin?.toFixed(d) ?? "—"}</td>
                <td className="px-3 py-2">{r.atrLegin?.toFixed(d) ?? "—"}</td>
                <td className="px-3 py-2"><Badge variant="destructive">FAILED</Badge></td>
                <td className="min-w-64 px-3 py-2 text-bear">{r.reason}</td>
              </tr>); })}
          </tbody>
        </table>
      </div>}
      <Pager page={f.page} pages={f.pages} onPage={f.setPage} />
    </div>
  );
}
