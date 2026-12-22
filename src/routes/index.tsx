import { toast } from "sonner";
import { createFileRoute } from "@tanstack/react-router";
import { useEffect, useMemo, useRef, useState } from "react";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Checkbox } from "@/components/ui/checkbox";
import { Switch } from "@/components/ui/switch";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { scanLatest, rejectionsLatest, gradeBody, tpMultipleFor, bufferUnit, symbolPads, FRESH_LOOKBACK, VOLUME_LABEL, type VolumeMode, type Candle, type Signal } from "@/lib/patterns";
import { TradeLedger, DetectedHistory } from "@/components/history-tabs";
import { SYMBOLS, SYMBOL_GROUPS, TIMEFRAMES, MAX_SYMBOLS, MAX_TIMEFRAMES, seedCandles, advance, digits } from "@/lib/mock-feed";
import { readVps, readPositions, pnlTotals, saveVolume, type Position, saveWatchlist, saveAtrPeriod, saveTrading, timeframeSeconds, DEFAULT_TRADING, type TradingSettings, timeframeCode, heartbeatFresh, timeframeLabel, type Heartbeat, type DisplaySignal, type DisplayRejection } from "@/lib/vps-feed";
import { deployFiles } from "@/lib/deploy-files";
import { CONNECTION_STORAGE_KEY, restoreConnection, rememberConnection, connectionIssue, scannerState, formatSignalTime, reportFailure, startVpsPolling } from "@/lib/vps-connection";

export const Route = createFileRoute("/")({
  head: () => ({
    meta: [
      { title: "LBL Scanner — Pepperstone cTrader pattern automation" },
      { name: "description", content: "Scan up to 6 Pepperstone symbols, each with its own set of up to 13 timeframes, for Legin-Boring-Legout setups and auto-calculate limit orders." },
      { property: "og:title", content: "LBL Scanner — cTrader pattern automation" },
      { property: "og:description", content: "Legin-Boring-Legout scanner with limit price, stop loss and VPS export." },
      { property: "og:type", content: "website" },
      { name: "twitter:card", content: "summary" },
    ],
  }),
  component: Dashboard,
});

type Settings = { accountId: string; mock: boolean; autoExecute: boolean; rr: number; atrPeriod: number };
const DEFAULT_TFS = ["15 SEC", "30 SEC", "1 MIN", "5 MIN", "15 MIN", "1 HR"];
const DEFAULT_SETTINGS: Settings = { accountId: "", mock: false, autoExecute: true, rr: 2, atrPeriod: 14 };

function Dashboard() {
  const [symbols, setSymbols] = useState<string[]>(["US100", "EURUSD", "GBPUSD", "XAUUSD", "US500", "BTCUSD"]);
  const [tfMap, setTfMap] = useState<Record<string, string[]>>({});
  const [editing, setEditing] = useState("US100");
  const [query, setQuery] = useState("");
  const [settings, setSettings] = useState<Settings>(DEFAULT_SETTINGS);
  const [apiUrl, setApiUrl] = useState("/api");
  const [apiKey, setApiKey] = useState("");
  const [activeConnection, setActiveConnection] = useState<{ url: string; key: string } | null>(null);
  const [heartbeat, setHeartbeat] = useState<Heartbeat | null>(null);
  const latestHeartbeat = useRef<Heartbeat | null>(null);
  const [serverWatchlist, setServerWatchlist] = useState<Record<string, string[]>>({});
  const [connectionError, setConnectionError] = useState("");
  const [lastRead, setLastRead] = useState<number | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [clock, setClock] = useState(0);
  const [storageNotice, setStorageNotice] = useState("");
  const [dirty, setDirty] = useState(false);
  const [saveMsg, setSaveMsg] = useState("");
  const [saving, setSaving] = useState(false);
  const [positions, setPositions] = useState<Position[]>([]);
  const [positionsError, setPositionsError] = useState("");
  const [volumeLots, setVolumeLots] = useState<number | null>(null);
  const [lotsInput, setLotsInput] = useState("");
  const [lotsMsg, setLotsMsg] = useState("");
  const [savingLots, setSavingLots] = useState(false);
  const [trading, setTrading] = useState<TradingSettings>(DEFAULT_TRADING);
  const saveLots = async () => {
    if (!activeConnection) { setLotsMsg("Connect to the VPS first (VPS Connection tab)."); return; }
    const lots = Number(lotsInput);
    setSavingLots(true); setLotsMsg("");
    try { await saveVolume(activeConnection.url, activeConnection.key, lots); setVolumeLots(Math.round(lots * 100) / 100); setLotsMsg("Saved. The next order uses this size."); }
    catch (e) { setLotsMsg(e instanceof Error ? e.message : "Save failed."); }
    finally { setSavingLots(false); }
  };
  useEffect(() => {
    // Show what the VPS is scanning in the picker, unless the user has unsaved edits.
    if (settings.mock || dirty || !Object.keys(serverWatchlist).length) return;
    setSymbols(Object.keys(serverWatchlist));
    setTfMap(Object.fromEntries(Object.entries(serverWatchlist).map(([k, v]) => [k, v.map(timeframeLabel)])));
    setEditing((e) => (e in serverWatchlist ? e : Object.keys(serverWatchlist)[0] ?? e));
  }, [serverWatchlist, settings.mock, dirty]);
  const applyToVps = async () => {
    if (!activeConnection) { setSaveMsg("Connect to the VPS first (VPS Connection tab)."); return; }
    setSaving(true); setSaveMsg("");
    try {
      await saveWatchlist(activeConnection.url, activeConnection.key, Object.fromEntries(symbols.map((s) => [s, tfsPick(s)])));
      setDirty(false); setSaveMsg("Saved. The VPS engine restarts with the new list in about 10 seconds."); setRefresh((v) => v + 1);
    } catch (e) { setSaveMsg(e instanceof Error ? e.message : "Save failed."); }
    finally { setSaving(false); }
  };
  const tfsPick = (s: string) => tfMap[s] ?? DEFAULT_TFS;
  const tfsOf = (s: string) => settings.mock ? tfMap[s] ?? DEFAULT_TFS : (serverWatchlist[s] ?? []).map(timeframeLabel);
  const displaySymbols = settings.mock ? symbols : Object.keys(serverWatchlist);
  const pairs = useMemo(() => displaySymbols.flatMap((s) => tfsOf(s).map((tf) => [s, tf] as const)), [symbols, tfMap, settings.mock, serverWatchlist]);
  const allTfs = useMemo(() => [...new Set(pairs.map(([, tf]) => tf))], [pairs]);
  const [series, setSeries] = useState<Record<string, Candle[]>>({});
  const [signals, setSignals] = useState<DisplaySignal[]>([]);
  const [rejections, setRejections] = useState<DisplayRejection[]>([]);
  const [running, setRunning] = useState(true);
  const [conn, setConn] = useState<"disconnected" | "connecting" | "connected" | "error">("disconnected");
  const seen = useRef(new Set<string>());

  useEffect(() => {
    // Discard legacy browser-stored broker credentials. VPS owns broker authentication.
    try {
      localStorage.removeItem("lbl-settings");
      const saved = restoreConnection(localStorage);
      const savedUrl = localStorage.getItem("lbl-vps-url");
      if (saved) {
        setApiUrl(saved.url); setApiKey(saved.key);
        setActiveConnection(saved); setConn("connecting");
      } else if (savedUrl) setApiUrl(savedUrl);
    } catch { setStorageNotice("This browser cannot remember your connection. Keep this page open or allow site storage."); }
  }, []);
  useEffect(() => {
    setSeries({}); setSignals([]); setRejections([]); seen.current.clear();
  }, [settings.mock]);

  useEffect(() => {
    if (settings.mock || !activeConnection) return;
    let failures = 0;
    let remembered = false;
    return startVpsPolling({
      read: signal => readVps(activeConnection.url, activeConnection.key, signal),
      onResult: result => {
        latestHeartbeat.current = result.heartbeat; failures = 0;
        setHeartbeat(result.heartbeat); setServerWatchlist(result.watchlist);
        if (result.volumeLots !== null) { setVolumeLots(result.volumeLots); setLotsInput((v) => v === "" ? String(result.volumeLots) : v); } setTrading((cur) => JSON.stringify(cur) === JSON.stringify(result.trading) ? cur : result.trading); setSettings((cur) => cur.atrPeriod === result.atrPeriod ? cur : { ...cur, atrPeriod: result.atrPeriod });
        if (running) { setSignals(result.signals); setRejections(result.rejections); }
        setLastRead(Date.now()); setClock(Date.now()); setConnectionError("");
        setConn(heartbeatFresh(result.heartbeat) ? "connected" : "error");
        if (!heartbeatFresh(result.heartbeat)) setConnectionError(result.heartbeat.connected
          ? "VPS engine heartbeat is stale. Scanning cannot be confirmed. Rechecking automatically…"
          : "VPS engine is disconnected from cTrader. Scanning cannot be confirmed. Rechecking automatically…");
        if (!remembered) {
          try { rememberConnection(localStorage, activeConnection); setStorageNotice(""); remembered = true; }
          catch { setStorageNotice("Connection works, but this browser cannot save the key for your next visit."); }
        }
      },
      onError: (error, aborted) => {
        failures += 1;
        if (reportFailure(latestHeartbeat.current, failures) || !aborted && !(error instanceof TypeError)) {
          setConn("error"); setConnectionError(connectionIssue(error, aborted));
        }
      },
    });
  }, [activeConnection, settings.mock, running, refresh]);

  useEffect(() => {
    // Live PnL: the VPS marks positions to every tick; read the snapshot every second.
    if (settings.mock || !activeConnection) { setPositions([]); return; }
    return startVpsPolling({
      read: (signal) => readPositions(activeConnection.url, activeConnection.key, signal),
      onResult: (rows) => { setPositions(rows); setPositionsError(""); },
      onError: (error, aborted) => { if (!aborted) setPositionsError(error instanceof Error ? error.message : "Could not read positions."); },
      intervalMs: 1_000,
    });
  }, [activeConnection, settings.mock]);

  useEffect(() => {
    if (settings.mock || !activeConnection) return;
    const timer = setInterval(() => setClock(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [settings.mock, activeConnection]);

  useEffect(() => {
    if (!running || !settings.mock) return;
    const id = setInterval(() => {
      setSeries((prev) => {
        const next: Record<string, Candle[]> = {};
        const found: Signal[] = [];
        const failed: DisplayRejection[] = [];
        for (const [s, tf] of pairs) {
          const key = `${s}|${tf}`;
          const cur = advance(prev[key] ?? seedCandles(s), s);
          next[key] = cur;
          const rr = tpMultipleFor(timeframeSeconds(tf), trading.tpFast, trading.tpSlow);
          const opts = { ...trading, spread: 0, ...symbolPads(s, trading.buffersOn, trading.buffers) };
          for (const f of rejectionsLatest(cur, rr, settings.atrPeriod, opts))
            failed.push({ ...f, id: `${key}|${f.leginTime}|rej`, symbol: s, tf, time: Date.now() });
          const r = scanLatest(cur, rr, settings.atrPeriod, opts);
          const sk = `${key}|${r?.time}`;
          if (r && !seen.current.has(sk)) {
            seen.current.add(sk);
            found.push({ ...r, id: sk, symbol: s, tf, time: Date.now(), status: settings.autoExecute ? "PLACED" : "PENDING" });
          }
        }
        if (failed.length) setRejections((old) => [...failed, ...old].slice(0, 200));
        if (found.length) setSignals((old) => [...found, ...old].slice(0, 100));
        return next;
      });
      setSignals((old) => old.map((x) => (x.status === "PLACED" && Math.random() < 0.08 ? { ...x, status: "FILLED" } : x)));
    }, 1500);
    return () => clearInterval(id);
  }, [running, pairs, settings.mock, settings.atrPeriod, settings.autoExecute, trading]);

  const latestByCell = useMemo(() => {
    const m: Record<string, DisplaySignal> = {};
    for (const s of signals) { const k = `${s.symbol}|${s.tf}`; if (!m[k]) m[k] = s; }
    return m;
  }, [signals]);

  const toggle = (list: string[], set: (v: string[]) => void, v: string, max: number) =>
    set(list.includes(v) ? list.filter((x) => x !== v) : list.length >= max ? list : [...list, v]);

  const testConnection = () => {
    latestHeartbeat.current = null;
    setSettings(v => ({ ...v, mock: false }));
    setSeries({}); setSignals([]); setServerWatchlist({}); setHeartbeat(null); setLastRead(null);
    setConn("connecting"); setConnectionError("");

    setActiveConnection({ url: apiUrl, key: apiKey });
  };
  const liveHealthy = conn === "connected" && heartbeat !== null && heartbeatFresh(heartbeat, clock || Date.now());
  const healthError = connectionError || (activeConnection && heartbeat && !heartbeatFresh(heartbeat, clock || Date.now())
    ? "VPS engine is disconnected or its heartbeat is stale. Scanning cannot be confirmed. Rechecking automatically…" : "");
  const status = settings.mock ? "SIMULATED FEED" : liveHealthy ? `VPS ${heartbeat?.env?.toUpperCase() ?? "UNKNOWN"} · ${running ? "CONNECTED" : "PAUSED"}` : healthError ? "OFFLINE" : conn.toUpperCase();
  const statusColor = settings.mock ? "bg-muted-foreground" : liveHealthy ? "bg-bull" : healthError ? "bg-bear" : "bg-muted-foreground";

  return (
    <div className="min-h-screen bg-background font-sans text-foreground">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-6 py-4">
        <div>
          <h1 className="text-xl font-bold tracking-tight"><span className="text-primary">LBL</span> Scanner</h1>
          <p className="text-xs text-muted-foreground">Legin · Boring · Legout — Pepperstone cTrader</p>
        </div>
        <div className="flex flex-wrap items-center gap-4 font-mono text-xs">
          <span className="flex items-center gap-2"><span className={`h-2 w-2 rounded-full ${statusColor} ${running ? "animate-pulse" : ""}`} />{status}</span>
          <span className="text-muted-foreground">{displaySymbols.length}/{MAX_SYMBOLS} SYM · {pairs.length} FEEDS · {signals.length} SIG</span>
          <Button size="sm" variant={running ? "secondary" : "default"} onClick={() => setRunning(!running)}>{running ? "Pause display" : "Resume display"}</Button>
        </div>
      </header>

      <Tabs defaultValue="scanner" className="p-6">
        <TabsList className="h-auto flex-wrap justify-start gap-1">
          <TabsTrigger value="scanner">Scanner</TabsTrigger>
          <TabsTrigger value="signals">Signals & Orders</TabsTrigger>
          <TabsTrigger value="positions">Positions & PnL</TabsTrigger>
          <TabsTrigger value="ledger">Trade Ledger</TabsTrigger>
          <TabsTrigger value="detected">Detected Trades</TabsTrigger>
          <TabsTrigger value="rules">Rules</TabsTrigger>
          <TabsTrigger value="setup">Symbols & Timeframes</TabsTrigger>
          <TabsTrigger value="settings">VPS Connection</TabsTrigger>
          <TabsTrigger value="deploy">VPS Export</TabsTrigger>
        </TabsList>

        {!settings.mock && healthError && <div role="alert" className="mt-4 rounded-md border border-bear/40 bg-bear/10 p-3 text-sm text-bear">{healthError}</div>}

        <TabsContent value="scanner" className="mt-4 space-y-6">
          {!settings.mock && <div className="space-y-2 text-sm">
            {!activeConnection && <p className="text-muted-foreground">VPS not connected. Enter your API address and key in VPS Connection.</p>}
            {heartbeat && <p className="font-mono text-xs text-muted-foreground">Account {heartbeat.account_id ?? "—"} · {heartbeat.env ?? "unknown"} · {heartbeat.detail} · Last read {lastRead ? new Date(lastRead).toLocaleTimeString() : "—"}</p>}
            {activeConnection && <p className="text-xs text-muted-foreground">VPS signals and order responses only; live prices and candle charts are not supplied by this API. Pausing this display does not stop VPS trading.</p>}
            {activeConnection && <Button variant="outline" size="sm" onClick={() => setRefresh(v => v + 1)}>Refresh now</Button>}
          </div>}
          <div className="overflow-x-auto rounded-md border border-border">
            <table className="w-full border-collapse font-mono text-xs">
              <thead><tr className="bg-card">
                <th className="sticky left-0 bg-card px-3 py-2 text-left text-muted-foreground">SYMBOL</th>
                {allTfs.map((tf) => <th key={tf} className="px-2 py-2 text-muted-foreground">{tf}</th>)}
              </tr></thead>
              <tbody>
                {displaySymbols.map((s) => (
                  <tr key={s} className="border-t border-border">
                    <td className="sticky left-0 bg-background px-3 py-2 font-semibold">{s}<div className="text-[10px] font-normal text-muted-foreground">{series[`${s}|${tfsOf(s)[0]}`]?.at(-1)?.c.toFixed(digits(s)) ?? "—"}</div></td>
                    {allTfs.map((tf) => tfsOf(s).includes(tf) ? <Cell key={tf} live={!settings.mock} healthy={liveHealthy} running={running} candles={series[`${s}|${tf}`]} sig={latestByCell[`${s}|${tf}`]} /> : <td key={tf} className="px-2 py-2 text-center text-muted-foreground/40">·</td>)}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {!settings.mock && <PositionsPanel positions={positions} error={positionsError} compact />}
          <SignalTable signals={signals.slice(0, 8)} />
        </TabsContent>

        <TabsContent value="positions" className="mt-4">{settings.mock ? <p className="rounded-md border border-dashed border-border p-6 text-center text-sm text-muted-foreground">Live PnL comes from the VPS. Turn off simulated data and connect the VPS.</p> : <PositionsPanel positions={positions} error={positionsError} />}</TabsContent>

        <TabsContent value="signals" className="mt-4"><SignalTable signals={signals} /></TabsContent>

        <TabsContent value="ledger" className="mt-4"><TradeLedger connection={settings.mock ? null : activeConnection} fallback={settings.mock ? signals : []} /></TabsContent>

        <TabsContent value="detected" className="mt-4"><DetectedHistory connection={settings.mock ? null : activeConnection} fallback={settings.mock ? rejections : []} /></TabsContent>

        <TabsContent value="rules" className="mt-4">
          <RulesTab atrPeriod={settings.atrPeriod} symbols={displaySymbols} trading={trading} onTrading={async (t) => {
            if (!settings.mock && activeConnection) {
              try { await saveTrading(activeConnection.url, activeConnection.key, t); toast.success("Trade rules saved to VPS — applied to the next setup."); }
              catch (e) { toast.error(e instanceof Error ? e.message : "Could not save trade rules."); return; }
            } else toast.success("Trade rules applied to simulated scanner.");
            setTrading(t);
          }} onAtr={async (n) => {
            if (!settings.mock && activeConnection) {
              try { await saveAtrPeriod(activeConnection.url, activeConnection.key, n); toast.success(`ATR(${n}) saved to VPS — scanner restarts with it.`); }
              catch (e) { toast.error(e instanceof Error ? e.message : "Could not save ATR period."); return; }
            }
            setSettings((cur) => ({ ...cur, atrPeriod: n }));
          }} />
        </TabsContent>

        <TabsContent value="setup" className="mt-4 grid gap-6 md:grid-cols-2">
          {!settings.mock && <section className="md:col-span-2 rounded-md border border-border bg-card p-4">
            <h2 className="mb-1 font-semibold">Trade size</h2>
            <p className="mb-3 text-xs text-muted-foreground">Lots per order placed by the scanner. Current on VPS: <span className="font-mono">{volumeLots ?? "—"}</span> lots. Applies to the next order; the scanner keeps running. The broker's minimum and step are checked, and size is never increased automatically.</p>
            <div className="flex flex-wrap items-end gap-2">
              <div className="space-y-1"><Label htmlFor="trade-lots">Lots</Label><Input id="trade-lots" type="number" min={0.01} max={100} step={0.01} value={lotsInput} onChange={(e) => setLotsInput(e.target.value)} className="w-28 font-mono" /></div>
              {[0.01, 0.1, 1].map((d) => <Button key={d} variant="outline" size="sm" onClick={() => setLotsInput((v) => String(Math.min(100, Math.round(((Number(v) || 0) + d) * 100) / 100)))}>+{d}</Button>)}
              <Button onClick={saveLots} disabled={savingLots || !activeConnection || !lotsInput}>{savingLots ? "Saving…" : "Save trade size"}</Button>
            </div>
            {lotsMsg && <p role="status" className="mt-2 text-sm">{lotsMsg}</p>}
          </section>}
          {!settings.mock && <div className="md:col-span-2 rounded-md border border-border bg-card p-4"><div className="mb-2 flex flex-wrap items-center justify-between gap-3"><h2 className="font-semibold">{liveHealthy ? "VPS is scanning" : "VPS scanning not confirmed"} · {pairs.length} feeds</h2><Button onClick={applyToVps} disabled={saving || !activeConnection}>{saving ? "Saving…" : "Save & apply to VPS"}</Button></div>
            <p className="mb-3 text-xs text-muted-foreground">{dirty ? "You have unsaved changes below." : "Pick tickers and timeframes below, then press Save & apply."} Second timeframes start empty and need a few minutes of live ticks.</p>
            {saveMsg && <p role="status" className="mb-2 text-sm">{saveMsg}</p>}
            {Object.entries(serverWatchlist).map(([symbol, frames]) => <p key={symbol} className="mb-2 break-words font-mono text-xs"><strong>{symbol}</strong> · {frames.length} timeframes · {frames.map(timeframeLabel).join(", ")}</p>)}
          </div>}
          <div className="contents">
          <section className="rounded-md border border-border bg-card p-4">
            <h2 className="mb-1 font-semibold">Symbols <span className="font-mono text-xs text-muted-foreground">({symbols.length}/{MAX_SYMBOLS})</span></h2>
            <p className="mb-3 text-xs text-muted-foreground">Pepperstone cTrader catalogue. Pick up to 6. Type any other symbol name and press Enter to add it.</p>
            <Input placeholder="Search or add symbol…" value={query} onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => { const v = query.trim(); if (e.key === "Enter" && v && !symbols.includes(v) && symbols.length < MAX_SYMBOLS) { setDirty(true); setSymbols([...symbols, v]); setEditing(v); setQuery(""); } }} className="mb-3 font-mono" />
            <div className="max-h-96 space-y-3 overflow-y-auto pr-1">
              {Object.entries(SYMBOL_GROUPS).map(([g, list]) => {
                const shown = list.filter((s) => s.toLowerCase().includes(query.toLowerCase()));
                if (!shown.length) return null;
                return (
                  <div key={g}>
                    <div className="mb-1 text-[10px] uppercase tracking-wider text-muted-foreground">{g}</div>
                    <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-3">
                      {shown.map((s) => (
                        <label key={s} className="flex items-center gap-2 font-mono text-xs">
                          <Checkbox checked={symbols.includes(s)} disabled={!symbols.includes(s) && symbols.length >= MAX_SYMBOLS} onCheckedChange={() => { setDirty(true); toggle(symbols, setSymbols, s, MAX_SYMBOLS); if (!symbols.includes(s)) setEditing(s); }} />{s}
                        </label>
                      ))}
                    </div>
                  </div>
                );
              })}
            </div>
            {symbols.filter((s) => !SYMBOLS.includes(s)).length > 0 && <p className="mt-2 font-mono text-xs">Custom: {symbols.filter((s) => !SYMBOLS.includes(s)).map((s) => <button key={s} className="mr-2 underline" onClick={() => { setDirty(true); setSymbols(symbols.filter((x) => x !== s)); }}>{s} ×</button>)}</p>}
          </section>
          <section className="rounded-md border border-border bg-card p-4">
            <h2 className="mb-1 font-semibold">Timeframes per symbol</h2>
            <p className="mb-3 text-xs text-muted-foreground">Each symbol has its own timeframes — up to {MAX_TIMEFRAMES} each. Choose a symbol, then tick its timeframes.</p>
            <div className="mb-3 flex flex-wrap gap-1.5">
              {symbols.map((s) => (
                <Button key={s} size="sm" variant={editing === s ? "default" : "outline"} className="font-mono text-xs" onClick={() => setEditing(s)}>{s} <span className="ml-1 opacity-70">{tfsPick(s).length}</span></Button>
              ))}
            </div>
            {symbols.includes(editing) ? (() => {
              const cur = tfsPick(editing);
              const set = (v: string[]) => { setDirty(true); setTfMap({ ...tfMap, [editing]: TIMEFRAMES.filter((x) => v.includes(x)) }); };
              return (<>
                <div className="mb-2 flex items-center justify-between font-mono text-xs"><span>{editing}: {cur.length}/{MAX_TIMEFRAMES}</span>
                  <button className="underline text-muted-foreground" onClick={() => { const n: Record<string, string[]> = { ...tfMap }; symbols.forEach((s) => (n[s] = cur)); setTfMap(n); setDirty(true); }}>Copy to all symbols</button></div>
                <div className="grid grid-cols-3 gap-2">
                  {TIMEFRAMES.filter((t) => settings.mock || timeframeCode(t)).map((t) => (
                    <label key={t} className="flex items-center gap-2 font-mono text-sm">
                      <Checkbox checked={cur.includes(t)} disabled={!cur.includes(t) && cur.length >= MAX_TIMEFRAMES} onCheckedChange={() => toggle(cur, set, t, MAX_TIMEFRAMES)} />{t}
                    </label>
                  ))}
                </div>
              </>);
            })() : <p className="text-xs text-muted-foreground">Select a symbol above.</p>}
          </section>
          </div>
          <section className="rounded-md border border-border bg-card p-4 md:col-span-2 text-sm">
            <h2 className="mb-2 font-semibold">Pattern rules</h2>
            <ul className="grid gap-1 text-muted-foreground md:grid-cols-2">
              <li>• Legin: TR &gt; ATR(14), body ≥ 60% (80:20 perfect, 70:30 average, 60:40 normal)</li>
              <li>• Boring (1–3): every candle TR &lt; ATR, small body</li>
              <li>• Legout (1–3 candles): every candle TR &gt; ATR, body ≥ 60%; 2nd/3rd open at or beyond the previous close and never touch the entry edge</li>
              <li>• Size (High−Low): Legin ≥ 2× Boring, Legout total ≥ 2× Legin</li>
              <li>• Volume: each Legout &gt; Legin &gt; Boring</li><li>• Failed setups are listed in Detected Trades with the reason</li>
              <li>• Buy: limit = boring high, SL = boring low · Sell: limit = boring low, SL = boring high</li>
            </ul>
          </section>
        </TabsContent>

        <TabsContent value="settings" className="mt-4 max-w-xl space-y-4 rounded-md border border-border bg-card p-4">
          <div className="flex items-center justify-between gap-4"><div><Label htmlFor="simulation">Simulated data</Label><p className="text-xs text-muted-foreground">No broker orders; generated prices only.</p></div><Switch id="simulation" checked={settings.mock} onCheckedChange={(v) => { setSettings({ ...settings, mock: v }); setConn("disconnected"); }} /></div>
          <div className="space-y-1"><Label htmlFor="vps-url">VPS API address</Label><Input id="vps-url" value={apiUrl} onChange={e => setApiUrl(e.target.value.trim())} placeholder="/api or https://api.example.com" className="font-mono" /></div>
          <p className="text-xs text-muted-foreground">Use /api on your Netlify site. This HTTPS preview needs an HTTPS VPS address; http://103.77.155.79:8000 is blocked by browser security. Netlify's current proxy uses HTTP to the VPS, so that server-side connection is not encrypted.</p>
          <div className="space-y-1"><Label htmlFor="vps-key">VPS API key</Label><Input id="vps-key" type="password" autoComplete="off" value={apiKey} onChange={e => setApiKey(e.target.value)} className="font-mono" /></div>
          <p className="text-xs text-muted-foreground">Key is remembered on this browser and is not encrypted on this device. Disconnect forgets it. Broker credentials stay on your VPS. Rotate any key shared in screenshots.</p>
          <div className="flex flex-wrap items-center gap-3"><Button onClick={testConnection} disabled={conn === "connecting"}>Connect VPS</Button><Button variant="outline" onClick={() => { try { localStorage.removeItem(CONNECTION_STORAGE_KEY); localStorage.removeItem("lbl-vps-url"); setStorageNotice(""); } catch { setStorageNotice("Unable to forget the saved key. Clear this site's browser storage."); } setActiveConnection(null); setApiKey(""); setHeartbeat(null); setServerWatchlist({}); setSeries({}); setSignals([]); setLastRead(null); setConn("disconnected"); setConnectionError(""); }}>Disconnect</Button><span className="font-mono text-xs">{conn}</span></div>
          {storageNotice && <p role="status" className="text-sm text-muted-foreground">{storageNotice}</p>}
          <p className="text-xs text-muted-foreground">Connection is read-only. Trading is controlled by AUTO_EXECUTE on the VPS; “SENT” is a server response, not proof of a fill. Confirm orders in cTrader.</p>
          {settings.mock && <>
            <div className="flex items-center justify-between"><Label htmlFor="simulation-orders">Simulate order placement</Label><Switch id="simulation-orders" checked={settings.autoExecute} onCheckedChange={v => setSettings({ ...settings, autoExecute: v })} /></div>
            <div className="space-y-1"><Label htmlFor="rr">Simulation Reward : Risk</Label><Input id="rr" type="number" min={0.5} max={10} step={0.5} value={settings.rr} onChange={e => setSettings({ ...settings, rr: Math.min(10, Math.max(0.5, Number(e.target.value) || 2)) })} className="w-28 font-mono" /></div>
          </>}
        </TabsContent>

        <TabsContent value="deploy" className="mt-4"><DeployTab files={deployFiles({ symbols, timeframes: Object.fromEntries(symbols.map((s) => [s, tfsOf(s)])), rr: settings.rr, accountId: settings.accountId, atrPeriod: settings.atrPeriod })} /></TabsContent>
      </Tabs>
    </div>
  );
}

function Cell({ candles, sig, live, healthy, running }: { candles?: Candle[] | undefined; sig?: DisplaySignal | undefined; live: boolean; healthy: boolean; running: boolean }) {
  const state = scannerState(live ? healthy : true, running, sig?.type, sig?.time, Date.now(), sig?.status);
  const fresh = (!live || healthy) && sig && state !== "SCANNING" && Date.now() - sig.time < 15000;
  const pts = candles?.slice(-30) ?? [];
  const lo = Math.min(...pts.map((c) => c.l)), hi = Math.max(...pts.map((c) => c.h));
  const path = pts.map((c, i) => `${(i / 29) * 100},${30 - ((c.c - lo) / (hi - lo || 1)) * 28 - 1}`).join(" ");
  return (
    <td className={`border-l border-border px-1 py-1 text-center ${fresh ? (sig?.side === "BUY" ? "bg-bull/15" : "bg-bear/15") : ""}`}>
      {!live && <svg viewBox="0 0 100 30" className="h-6 w-full min-w-16" preserveAspectRatio="none"><polyline points={path} fill="none" stroke="currentColor" strokeWidth="1.2" className="text-muted-foreground" vectorEffect="non-scaling-stroke" /></svg>}
      <div className={`flex min-h-10 min-w-24 items-center justify-center gap-1 whitespace-nowrap text-[10px] ${state === "OFFLINE" ? "text-bear" : state === "PAUSED" ? "text-muted-foreground" : state !== "SCANNING" && sig?.side === "SELL" ? "text-bear" : "text-bull"}`}>
        {state === "SCANNING" && <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full bg-bull motion-safe:animate-pulse" />}{state}
      </div>
    </td>
  );
}

function money(v: number) { return `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(2)}`; }

function PositionsPanel({ positions, error, compact = false }: { positions: Position[]; error: string; compact?: boolean }) {
  const { net, unpriced } = pnlTotals(positions);
  const updated = positions.reduce((m, p) => Math.max(m, p.updatedAt ?? 0), 0);
  return (
    <section className="space-y-3" aria-label="Open positions">
      <div className="flex flex-wrap items-center gap-4 rounded-md border border-border bg-card p-3">
        <div><p className="text-xs text-muted-foreground">Open PnL (net)</p><p data-testid="open-pnl" className={`font-mono text-xl font-semibold ${net >= 0 ? "text-bull" : "text-bear"}`}>{positions.length ? money(net) : "0.00"}</p></div>
        <div><p className="text-xs text-muted-foreground">Open positions</p><p className="font-mono text-xl">{positions.length}</p></div>
        <p className="text-xs text-muted-foreground">Marked to the latest tick on the VPS (BUY at bid, SELL at ask), refreshed every second{updated ? ` · ${new Date(updated).toLocaleTimeString()}` : ""}. Shown in each symbol's quote currency (USD for gold, indices, crypto); cTrader shows the exact account-currency figure.{unpriced ? ` ${unpriced} position(s) have no live price yet.` : ""}</p>
      </div>
      {error && <p role="alert" className="text-sm text-bear">{error}</p>}
      {!compact && !positions.length && !error && <p className="rounded-md border border-dashed border-border p-6 text-center text-sm text-muted-foreground">No open positions.</p>}
      {positions.length > 0 && <div className="overflow-x-auto rounded-md border border-border">
        <table className="w-full font-mono text-xs">
          <thead className="bg-card text-muted-foreground"><tr>{["OPENED", "SYMBOL", "SOURCE", "SIDE", "LOTS", "ENTRY", "PRICE", "SL", "TP", "SWAP+COMM", "PnL"].map((h) => <th key={h} className="px-3 py-2 text-left">{h}</th>)}</tr></thead>
          <tbody>
            {positions.map((p) => { const d = digits(p.symbol); const total = p.pnl === null ? null : p.pnl + p.swap + p.commission; return (
              <tr key={p.id} className="border-t border-border">
                <td className="whitespace-nowrap px-3 py-2">{p.openedAt ? formatSignalTime(p.openedAt) : "—"}</td>
                <td className="px-3 py-2 font-semibold">{p.symbol}</td>
                <td className="px-3 py-2">{p.algo ? `Scanner ${p.pattern}` : "Manual"}</td>
                <td className={`px-3 py-2 font-semibold ${p.side === "BUY" ? "text-bull" : "text-bear"}`}>{p.side}</td>
                <td className="px-3 py-2">{p.lots ?? "—"}</td>
                <td className="px-3 py-2">{p.entry?.toFixed(d) ?? "—"}</td>
                <td className="px-3 py-2 text-primary">{p.current?.toFixed(d) ?? "—"}</td>
                <td className="px-3 py-2 text-bear">{p.sl?.toFixed(d) ?? "—"}</td>
                <td className="px-3 py-2 text-bull">{p.tp?.toFixed(d) ?? "—"}</td>
                <td className="px-3 py-2">{money(p.swap + p.commission)}</td>
                <td className={`px-3 py-2 font-semibold ${total === null ? "text-muted-foreground" : total >= 0 ? "text-bull" : "text-bear"}`}>{total === null ? "no price" : money(total)}</td>
              </tr>); })}
          </tbody>
        </table>
      </div>}
    </section>
  );
}

function SignalTable({ signals }: { signals: DisplaySignal[] }) {
  if (!signals.length) return <p className="rounded-md border border-dashed border-border p-6 text-center text-sm text-muted-foreground">No signals to display.</p>;
  return (
    <div className="overflow-x-auto rounded-md border border-border">
      <table className="w-full font-mono text-xs">
        <thead className="bg-card text-muted-foreground"><tr>{["TIME", "SYMBOL", "TF", "PATTERN", "SIDE", "BORING H", "BORING L", "LIMIT", "SL", "TP", "R:R", "BODY", "STATUS"].map((h) => <th key={h} className="px-3 py-2 text-left">{h}</th>)}</tr></thead>
        <tbody>
          {signals.map((s) => { const d = digits(s.symbol); return (
            <tr key={s.id} className="border-t border-border">
              <td className="whitespace-nowrap px-3 py-2">{formatSignalTime(s.time)}</td>
              <td className="px-3 py-2 font-semibold">{s.symbol}</td>
              <td className="px-3 py-2">{s.tf}</td>
              <td className="px-3 py-2">{s.type} {s.legoutIndex && <span className="text-muted-foreground">L{s.legoutIndex}</span>}</td>
              <td className={`px-3 py-2 font-semibold ${s.side === "BUY" ? "text-bull" : "text-bear"}`}>{s.side} LMT</td>
              <td className="px-3 py-2">{s.boringHigh.toFixed(d)}</td>
              <td className="px-3 py-2">{s.boringLow.toFixed(d)}</td>
              <td className="px-3 py-2 text-primary">{s.limit.toFixed(d)}</td>
              <td className="px-3 py-2 text-bear">{s.sl.toFixed(d)}</td>
              <td className="px-3 py-2 text-bull">{s.tp.toFixed(d)}</td>
              <td className="px-3 py-2">1:{s.rr}</td>
              <td className="px-3 py-2 text-muted-foreground">{s.bodyRatioLegin !== undefined && s.bodyRatioLegout !== undefined ? gradeBody(Math.min(s.bodyRatioLegin, s.bodyRatioLegout)) : "—"}</td>
              <td className="px-3 py-2"><Badge variant={s.status === "FILLED" ? "default" : "secondary"}>{s.status}</Badge>{s.note && <div className={`mt-1 max-w-64 whitespace-normal ${s.status === "REJECTED" ? "text-bear" : ["ACCEPTED", "FILLED", "PARTIALLY_FILLED"].includes(s.status) ? "text-bull" : "text-muted-foreground"}`}>{s.note}</div>}</td>
            </tr>); })}
        </tbody>
      </table>
    </div>
  );
}

function DeployTab({ files }: { files: Record<string, string> }) {
  const names = Object.keys(files);
  const [sel, setSel] = useState<string>(names[0] ?? "");
  const download = (name: string) => {
    const url = URL.createObjectURL(new Blob([files[name] ?? ""], { type: "text/plain" }));
    const a = document.createElement("a"); a.href = url; a.download = name; a.click(); URL.revokeObjectURL(url);
  };
  return (
    <div className="grid gap-4 md:grid-cols-[200px_1fr]">
      <div className="space-y-1">
        {names.map((n) => <button key={n} onClick={() => setSel(n)} className={`block w-full rounded px-3 py-2 text-left font-mono text-sm ${sel === n ? "bg-secondary text-primary" : "text-muted-foreground hover:bg-muted"}`}>{n}</button>)}
        <Button className="mt-3 w-full" onClick={() => names.forEach(download)}>Download all</Button>
      </div>
      <div className="rounded-md border border-border bg-card">
        <div className="flex items-center justify-between border-b border-border px-4 py-2 font-mono text-xs"><span>{sel}</span>
          <div className="flex gap-2"><Button size="sm" variant="secondary" onClick={() => navigator.clipboard.writeText(files[sel] ?? "")}>Copy</Button><Button size="sm" variant="secondary" onClick={() => download(sel)}>Download</Button></div></div>
        <pre className="max-h-[560px] overflow-auto p-4 font-mono text-xs leading-relaxed">{files[sel] ?? ""}</pre>
      </div>
    </div>
  );
}

function RulesTab({ atrPeriod, symbols, trading, onAtr, onTrading }: { atrPeriod: number; symbols: string[]; trading: TradingSettings; onAtr: (n: number) => void; onTrading: (t: TradingSettings) => Promise<void> | void }) {
  const [draft, setDraft] = useState<TradingSettings>(trading);
  const [saving, setSaving] = useState(false);
  useEffect(() => setDraft(trading), [trading]);
  const set = <K extends keyof TradingSettings>(k: K, v: TradingSettings[K]) => setDraft((d) => ({ ...d, [k]: v }));
  const pad = [draft.slSpread && "live spread", draft.slBufferOn && `${draft.slBufferPct}% of the border price`, draft.buffersOn && "that ticker's stop buffer"].filter(Boolean).join(" + ");
  const entryPad = [draft.entrySpread && "live spread", draft.buffersOn && "that ticker's entry buffer"].filter(Boolean).join(" + ");
  const bufferSymbols = [...new Set([...symbols, ...Object.keys(draft.buffers)])];
  const setBuffer = (sym: string, k: "entry" | "sl", n: number) => setDraft((d) => ({ ...d, buffers: { ...d.buffers, [sym]: { entry: d.buffers[sym]?.entry ?? 0, sl: d.buffers[sym]?.sl ?? 0, [k]: n } } }));
  const Tick = ({ id, label, hint, checked, onChange }: { id: string; label: string; hint: string; checked: boolean; onChange: (v: boolean) => void }) => (
    <div className="flex items-start gap-2"><Checkbox id={id} className="mt-0.5" checked={checked} onCheckedChange={(v) => onChange(v === true)} /><div><Label htmlFor={id}>{label}</Label><p className="text-xs text-muted-foreground">{hint}</p></div></div>
  );
  const rules = [
    ["Pre-legin", "The candle right before the leg-in must have the same colour as the leg-in (green before a green leg-in, red before a red one), otherwise the setup is rejected."],
    ["Leg-in", `True Range > ATR(${atrPeriod}); body ≥ 60% of range (80:20 perfect, 70:30 average, 60:40 normal).`],
    ["Boring base", `1 to 3 consecutive small-body candles (body < 50%); every one must have True Range < ATR(${atrPeriod}), otherwise the setup is rejected.`],
    ["Leg-out", `1 to 3 candles right after the base, same direction; every one must have True Range > ATR(${atrPeriod}) and body ≥ 60%, and none may touch the base's far edge (low for buys, high for sells), otherwise the setup is rejected.`],
    ["Leg-out momentum", draft.legoutRule ? "ON — the 2nd and 3rd leg-out must open at or above the previous leg-out's close for buys (at or below for sells), and their wick must not touch the boring high for buys (boring low for sells)." : "OFF — the 2nd and 3rd leg-out only need the same colour as the 1st."],
    ["Fresh zone", draft.freshZone ? `ON — if any of the ${FRESH_LOOKBACK} candles before the leg-in already traded inside the base zone, the zone counts as used ("chal chuka hai") and the setup is rejected.` : "OFF — zones are traded even if price was at that level shortly before."],
    ["Size (wick to wick)", `Candle size = High − Low. Leg-in ≥ ${draft.leginSize}× each boring candle; leg-out size (1st candle, or 1st+2nd, or 1st+2nd+3rd, whichever comes first) ≥ ${draft.legoutSize}× leg-in.`],
    ["Volume", `Leg-in volume > every boring candle; leg-out volume ${VOLUME_LABEL[draft.legoutVolume]}.`],
    ["Zone", "Zone high = highest high of the boring candles; zone low = lowest low."],
    ["Bullish (RBR / DBR)", `Buy Limit at zone high${entryPad ? ` plus ${entryPad}` : ""}; Stop Loss at zone low${pad ? ` minus ${pad}` : ""}.`],
    ["Bearish (RBD / DBD)", `Sell Limit at zone low${entryPad ? ` minus ${entryPad}` : ""}; Stop Loss at zone high${pad ? ` plus ${pad}` : ""}.`],
    ["Broker minimum stop", draft.autoPadSl ? "ON — if the stop is closer to the entry than the broker allows, it is moved out to exactly the broker minimum and the target keeps the same multiple of the new risk. The entry is not moved." : "OFF — an order whose stop is closer than the broker allows is not sent and is shown as rejected."],
    ["Order expiry", draft.ttlOn ? `ON — a limit order still unfilled after ${draft.ttlCandles} candles of its timeframe is cancelled${draft.ttlRunaway ? "; it is also cancelled once price has run 1.5× risk away from the closest it came to the entry" : ""}.` : "OFF — limit orders stay open until filled or cancelled by hand."],
    ["Target", `Risk = |entry − stop loss| (includes any buffer). Take profit = entry ± ${draft.tpFast}× risk under 5 minutes, ${draft.tpSlow}× risk on 5 minutes and up.`],
  ];
  const Presets = ({ label, id, values, value, onPick, min, max, step, suffix }: { label: string; id: string; values: number[]; value: number; onPick: (n: number) => void; min: number; max: number; step: number; suffix: string }) => (
    <div className="space-y-1">
      <Label htmlFor={id}>{label}</Label>
      <div className="flex flex-wrap items-center gap-2">
        {values.map((n) => <Button key={n} size="sm" variant={value === n ? "default" : "outline"} onClick={() => onPick(n)}>{n}{suffix}</Button>)}
        <Input id={id} aria-label={`${label} custom`} type="number" min={min} max={max} step={step} value={value} onChange={(e) => { const n = Number(e.target.value); if (Number.isFinite(n)) onPick(n); }} className="w-20 font-mono" />
      </div>
    </div>
  );
  return (
    <div className="grid gap-6 md:grid-cols-[380px_1fr]">
      <div className="space-y-4">
        <div className="space-y-3 rounded-md border border-border bg-card p-4">
          <h3 className="text-sm font-semibold">ATR period</h3>
          <p className="text-xs text-muted-foreground">True Range = max(High−Low, |High−prev Close|, |Low−prev Close|). ATR = TradingView ta.atr: Wilder smoothing, ATR = (previous ATR × (N−1) + TR) ÷ N, including the current candle.</p>
          <div className="flex gap-2">
            {[14, 100].map((n) => (
              <Button key={n} size="sm" variant={atrPeriod === n ? "default" : "outline"} onClick={() => onAtr(n)}>ATR {n}</Button>
            ))}
          </div>
          <p className="font-mono text-xs">Active: ATR({atrPeriod})</p>
        </div>
        <div className="space-y-4 rounded-md border border-border bg-card p-4">
          <h3 className="text-sm font-semibold">Trade settings</h3>
          <Presets label="Take profit under 5 min (× risk)" id="tp-fast" values={[1.5, 2, 3]} value={draft.tpFast} onPick={(n) => set("tpFast", n)} min={0.1} max={20} step={0.1} suffix="R" />
          <Presets label="Take profit 5 min and up (× risk)" id="tp-slow" values={[2, 3, 4]} value={draft.tpSlow} onPick={(n) => set("tpSlow", n)} min={0.1} max={20} step={0.1} suffix="R" />
          <div className="space-y-2">
            <p className="text-sm font-medium">Entry price</p>
            <Tick id="entry-spread" label="Add live spread to limit entry" hint="Buy limit = zone high + spread; sell limit = zone low − spread. Off: entry sits exactly on the zone edge." checked={draft.entrySpread} onChange={(v) => set("entrySpread", v)} />
          </div>
          <div className="space-y-2">
            <p className="text-sm font-medium">Stop loss padding</p>
            <div className="flex items-center gap-2"><Checkbox id="sl-spread" checked={draft.slSpread} onCheckedChange={(v) => set("slSpread", v === true)} /><Label htmlFor="sl-spread">Add live spread to stop loss</Label></div>
            <div className="flex flex-wrap items-center gap-2">
              <Checkbox id="sl-buffer" checked={draft.slBufferOn} onCheckedChange={(v) => set("slBufferOn", v === true)} /><Label htmlFor="sl-buffer">Add custom buffer</Label>
              <Input aria-label="Buffer percent of price" type="number" min={0} max={5} step={0.01} value={draft.slBufferPct} disabled={!draft.slBufferOn} onChange={(e) => { const n = Number(e.target.value); if (Number.isFinite(n)) set("slBufferPct", n); }} className="w-20 font-mono" /><span className="text-xs text-muted-foreground">% of price</span>
            </div>
            <p className="text-xs text-muted-foreground">All off: stop loss sits exactly on the zone edge.</p>
            <Tick id="auto-pad" label="Widen stop to the broker minimum" hint="Only when the zone is tighter than the broker allows. Off: such orders are rejected instead." checked={draft.autoPadSl} onChange={(v) => set("autoPadSl", v)} />
          </div>
          <div className="space-y-2">
            <p className="text-sm font-medium">Per-ticker buffers</p>
            <Tick id="buffers-on" label="Use per-ticker entry and stop buffers" hint="Each ticker in its own unit. Entry buffer moves the limit toward the market; SL buffer moves the stop further away. 0 = no buffer." checked={draft.buffersOn} onChange={(v) => set("buffersOn", v)} />
            {!bufferSymbols.length && <p className="text-xs text-muted-foreground">Connect the VPS or pick tickers to set their buffers.</p>}
            {bufferSymbols.map((sym) => { const u = bufferUnit(sym); return (
              <div key={sym} className="rounded border border-border p-2">
                <p className="mb-1 font-mono text-xs font-semibold">{sym} <span className="font-normal text-muted-foreground">· unit: {u.unit}{u.unit === "pips" ? ` (1 pip = ${u.size})` : u.unit === "points" ? " (1 point = 1.0 in price)" : ` (price in ${u.unit}, e.g. 0.50)`}</span></p>
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  {(["entry", "sl"] as const).map((k) => <label key={k} className="flex items-center gap-1.5 text-xs">{k === "entry" ? "Entry" : "SL"}
                    <Input aria-label={`${sym} ${k === "entry" ? "entry" : "stop loss"} buffer in ${u.unit}`} type="number" min={0} step="any" disabled={!draft.buffersOn} value={draft.buffers[sym]?.[k] ?? 0} onChange={(e) => { const n = Number(e.target.value); if (Number.isFinite(n) && n >= 0) setBuffer(sym, k, n); }} className="h-8 w-20 font-mono" />
                    <span className="font-mono text-muted-foreground">{u.unit}</span></label>)}
                </div>
              </div>); })}
          </div>
          <div className="space-y-2">
            <p className="text-sm font-medium">Filters</p>
            <Tick id="fresh-zone" label={'Fresh zone filter ("chal chuka hai")'} hint={`Reject a zone if price already traded inside it during the ${FRESH_LOOKBACK} candles before the leg-in.`} checked={draft.freshZone} onChange={(v) => set("freshZone", v)} />
            <Tick id="legout-rule" label="Leg-out momentum rule" hint="2nd/3rd leg-out must open at or beyond the previous close and must not touch the boring high (buy) or low (sell)." checked={draft.legoutRule} onChange={(v) => set("legoutRule", v)} />
          </div>
          <div className="space-y-2">
            <p className="text-sm font-medium">Order expiry</p>
            <Tick id="ttl-on" label="Cancel unfilled limit orders" hint="After the chosen number of candles of the order's timeframe." checked={draft.ttlOn} onChange={(v) => set("ttlOn", v)} />
            <div className="flex flex-wrap items-center gap-2 pl-6">
              {[5, 6, 8].map((n) => <Button key={n} size="sm" disabled={!draft.ttlOn} variant={draft.ttlCandles === n ? "default" : "outline"} onClick={() => set("ttlCandles", n)}>{n}</Button>)}
              <Input aria-label="Candles before an unfilled order is cancelled" type="number" min={1} max={50} step={1} disabled={!draft.ttlOn} value={draft.ttlCandles} onChange={(e) => { const n = Math.round(Number(e.target.value)); if (n >= 1 && n <= 50) set("ttlCandles", n); }} className="h-8 w-16 font-mono" /><span className="text-xs text-muted-foreground">candles</span>
            </div>
            <div className={draft.ttlOn ? "pl-6" : "pl-6 opacity-50"}><Tick id="ttl-runaway" label="Also cancel when price runs 1.5R away" hint="Measured from the closest price came to the entry since the order was placed." checked={draft.ttlRunaway} onChange={(v) => draft.ttlOn && set("ttlRunaway", v)} /></div>
          </div>
          <Presets label="Leg-in size (× boring)" id="legin-size" values={[1.5, 2]} value={draft.leginSize} onPick={(n) => set("leginSize", n)} min={1} max={10} step={0.1} suffix="×" />
          <Presets label="Leg-out size (× leg-in)" id="legout-size" values={[1.5, 2]} value={draft.legoutSize} onPick={(n) => set("legoutSize", n)} min={1} max={10} step={0.1} suffix="×" />
          <div className="space-y-1">
            <p className="text-sm font-medium">Leg-out volume</p>
            <div className="flex flex-wrap gap-2">
              {(["gt", "gte", "lt", "any"] as VolumeMode[]).map((m) => <Button key={m} size="sm" variant={draft.legoutVolume === m ? "default" : "outline"} onClick={() => set("legoutVolume", m)}>{VOLUME_LABEL[m]}</Button>)}
            </div>
          </div>
          <Button className="w-full" disabled={saving} onClick={async () => { setSaving(true); try { await onTrading(draft); } finally { setSaving(false); } }}>{saving ? "Saving…" : "Save trade settings"}</Button>
        </div>
      </div>
      <ol className="space-y-2">
        {rules.map(([t, d], i) => (
          <li key={t} className="rounded-md border border-border bg-card p-3 text-sm">
            <span className="mr-2 font-mono text-xs text-muted-foreground">{i + 1}.</span><span className="font-semibold">{t}</span>
            <p className="mt-1 text-muted-foreground">{d}</p>
          </li>
        ))}
      </ol>
    </div>
  );
}
