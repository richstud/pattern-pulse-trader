import { z } from "zod";
import type { Signal, SymbolBuffers } from "./patterns";

const heartbeatSchema = z.object({
  connected: z.boolean(), updated_at: z.string().optional(), env: z.enum(["demo", "live"]).optional(),
  account_id: z.union([z.string(), z.number()]).optional(), detail: z.string(),
});
const configSchema = z.object({ watchlist: z.record(z.array(z.string())), reward_risk: z.number().optional(), atr_period: z.number().optional(), volume_lots: z.number().optional(),
  tp_rr_fast: z.number().optional(), tp_rr_slow: z.number().optional(), sl_add_spread: z.boolean().optional(), sl_buffer_enabled: z.boolean().optional(),
  sl_buffer_pct: z.number().optional(), legin_size_multiple: z.number().optional(), legout_size_multiple: z.number().optional(),
  legout_volume: z.enum(["gt", "gte", "lt", "any"]).optional(), size_multiple: z.number().optional(),
  entry_add_spread: z.boolean().optional(), symbol_buffers_enabled: z.boolean().optional(),
  symbol_buffers: z.record(z.object({ entry: z.number().optional(), sl: z.number().optional() })).nullable().optional(),
  sl_auto_pad_min: z.boolean().optional(), fresh_zone_filter: z.boolean().optional(), legout_rule: z.boolean().optional(),
  order_ttl_enabled: z.boolean().optional(), order_ttl_candles: z.number().optional(), order_ttl_runaway: z.boolean().optional() });
/** Trade rules editable from the dashboard. TP values are multiples of risk (entry-to-stop distance). */
export type TradingSettings = { tpFast: number; tpSlow: number; slSpread: boolean; slBufferOn: boolean; slBufferPct: number; leginSize: number; legoutSize: number; legoutVolume: "gt" | "gte" | "lt" | "any";
  /** Tick boxes. Defaults here must match the cfg.get defaults in vps/app (patterns.py, engine.py). */
  entrySpread: boolean; buffersOn: boolean; buffers: SymbolBuffers; autoPadSl: boolean; freshZone: boolean; legoutRule: boolean;
  ttlOn: boolean; ttlCandles: number; ttlRunaway: boolean };
export const DEFAULT_TRADING: TradingSettings = { tpFast: 2, tpSlow: 2, slSpread: false, slBufferOn: false, slBufferPct: 0.05, leginSize: 2, legoutSize: 2, legoutVolume: "gt",
  entrySpread: false, buffersOn: true, buffers: {}, autoPadSl: true, freshZone: true, legoutRule: true, ttlOn: true, ttlCandles: 6, ttlRunaway: true };
/** How many days of trades and failed setups the VPS keeps for the history tabs. */
export const HISTORY_DAYS = 30;
const num = z.coerce.number().nullable();
const positionSchema = z.object({
  position_id: z.string(), symbol: z.string(), side: z.enum(["BUY", "SELL"]), lots: num, entry: num, sl: num, tp: num,
  current_price: num, pnl: num, swap: num, commission: num, label: z.string().nullable(), comment: z.string().nullable(),
  opened_at: z.string().nullable(), updated_at: z.string().nullable(),
});
/** An open broker position; pnl is gross floating PnL in the symbol's quote currency, marked to the latest tick. */
export type Position = { id: string; symbol: string; side: "BUY" | "SELL"; lots: number | null; entry: number | null; sl: number | null; tp: number | null; current: number | null; pnl: number | null; swap: number; commission: number; algo: boolean; pattern: string; openedAt: number | null; updatedAt: number | null };
/** Net = floating price PnL + swap + commission. Positions without a live quote are left out and counted. */
export function pnlTotals(positions: Position[]) {
  let net = 0, priced = 0;
  for (const p of positions) if (p.pnl !== null) { net += p.pnl + p.swap + p.commission; priced += 1; }
  return { net, priced, unpriced: positions.length - priced };
}
export async function readPositions(base: string, key: string, signal: AbortSignal): Promise<Position[]> {
  const root = apiBase(base, window.location.origin);
  const response = await fetch(root + "positions", { headers: { "X-API-Key": key.trim() }, signal, cache: "no-store", credentials: "omit", redirect: "error" });
  if (response.status === 404) throw new Error("Live PnL needs the latest VPS version. Run git pull and docker compose up -d --build on the VPS.");
  if (!response.ok) throw new Error(`Positions request failed (${response.status}).`);
  return z.array(positionSchema).parse(await response.json()).map((r) => ({
    id: r.position_id, symbol: r.symbol, side: r.side, lots: r.lots, entry: r.entry, sl: r.sl, tp: r.tp, current: r.current_price,
    pnl: r.pnl, swap: r.swap ?? 0, commission: r.commission ?? 0, algo: r.label === "LBL", pattern: r.comment ?? "",
    openedAt: r.opened_at ? Date.parse(r.opened_at) : null, updatedAt: r.updated_at ? Date.parse(r.updated_at) : null,
  }));
}
const signalSchema = z.object({
  id: z.number(), created_at: z.string(), symbol: z.string(), timeframe: z.string(),
  code: z.enum(["RBR", "DBR", "DBD", "RBD"]), side: z.enum(["BUY", "SELL"]),
  boring_high: z.coerce.number(), boring_low: z.coerce.number(), limit_price: z.coerce.number(),
  sl: z.coerce.number(), tp: z.coerce.number(), status: z.string(), note: z.string().nullable(),
  // Trade life, present on VPS builds with the trade ledger.
  order_id: z.string().nullable().optional(), fill_price: z.number().nullable().optional(), filled_at: z.string().nullable().optional(),
  exit_price: z.number().nullable().optional(), exit_at: z.string().nullable().optional(), exit_reason: z.string().nullable().optional(),
  pnl: z.number().nullable().optional(),
});
const rejectionSchema = z.object({
  id: z.number(), created_at: z.string(), symbol: z.string(), timeframe: z.string(),
  boring_count: z.number().nullable(), legout_count: z.number().nullable(),
  tr_legin: z.coerce.number().nullable(), atr_legin: z.coerce.number().nullable(), reason: z.string(),
});
/** A Legin–Boring–Legout setup that was detected but failed a rule. */
export type DisplayRejection = { id: string; symbol: string; tf: string; boringCount: number; legoutCount: number; trLegin?: number | undefined; atrLegin?: number | undefined; reason: string; time: number };
export type Heartbeat = z.infer<typeof heartbeatSchema>;
export type DisplaySignal = Omit<Signal, "status" | "legoutIndex" | "bodyRatioLegin" | "bodyRatioLegout"> & {
  status: string; legoutIndex?: 1 | 2 | 3; bodyRatioLegin?: number; bodyRatioLegout?: number; note?: string;
  /** Broker order, fill and exit; pnl is realised, in account currency, including swap and commission. */
  orderId?: string | null; fillPrice?: number | null; filledAt?: number | null; exitPrice?: number | null; exitAt?: number | null;
  exitReason?: string | null; pnl?: number | null;
};
const when = (v: string | null | undefined) => (v ? Date.parse(v) : null);
const toSignal = (row: z.infer<typeof signalSchema>): DisplaySignal => ({
  id: `vps-${row.id}`, symbol: row.symbol, tf: timeframeLabel(row.timeframe), type: row.code, side: row.side,
  boringHigh: row.boring_high, boringLow: row.boring_low, limit: row.limit_price, sl: row.sl, tp: row.tp,
  rr: Math.abs(row.limit_price - row.sl) ? Number((Math.abs(row.tp - row.limit_price) / Math.abs(row.limit_price - row.sl)).toFixed(2)) : 0,
  time: Date.parse(row.created_at), status: row.status.toUpperCase(), note: row.note ?? "",
  orderId: row.order_id ?? null, fillPrice: row.fill_price ?? null, filledAt: when(row.filled_at), exitPrice: row.exit_price ?? null,
  exitAt: when(row.exit_at), exitReason: row.exit_reason ?? null, pnl: row.pnl ?? null,
});
const toRejection = (row: z.infer<typeof rejectionSchema>): DisplayRejection => ({
  id: `vps-r-${row.id}`, symbol: row.symbol, tf: timeframeLabel(row.timeframe), boringCount: row.boring_count ?? 0,
  legoutCount: row.legout_count ?? 0, trLegin: row.tr_legin ?? undefined, atrLegin: row.atr_legin ?? undefined,
  reason: row.reason, time: Date.parse(row.created_at),
});
export function timeframeLabel(tf: string): string {
  if (tf === "MN1") return "1 MN";
  const match = /^([SMHDW])(\d+)$/.exec(tf);
  if (!match) return tf;
  const units: Record<string, string> = { S: "SEC", M: "MIN", H: "HR", D: "D", W: "WK" };
  return `${match[2]} ${units[match[1] ?? ""] ?? tf}`;
}
export function heartbeatFresh(heartbeat: Heartbeat, now = Date.now()) {
  const timestamp = Date.parse(heartbeat.updated_at ?? "");
  return heartbeat.connected && Number.isFinite(timestamp) && now - timestamp < 90_000 && timestamp <= now + 10_000;
}
export function apiBase(value: string, origin: string) {
  const url = new URL(value.replace(/\/$/, "") + "/", origin);
  if (url.username || url.password || url.search || url.hash) throw new Error("Use an API URL without passwords, queries, or fragments.");
  if (url.protocol !== "https:" && url.protocol !== "http:") throw new Error("Use an HTTPS API URL.");
  if (origin.startsWith("https:") && url.protocol === "http:") throw new Error("HTTPS cannot connect directly to the HTTP VPS. Use /api on Netlify, or an HTTPS VPS address.");
  return url.href;
}
export async function readVps(base: string, key: string, signal: AbortSignal) {
  if (!key.trim()) throw new Error("Enter your VPS API key.");
  const root = apiBase(base, window.location.origin);
  async function read(path: string) {
    const response = await fetch(root + path, { headers: { "X-API-Key": key.trim() }, signal, cache: "no-store", credentials: "omit", redirect: "error" });
    if (response.status === 401) throw new Error("API key rejected. Check the VPS API key and recreate the API container after changing it.");
    if (response.status === 404) throw new Error("VPS API not found. /api works on the Netlify site only; this preview needs an HTTPS VPS address.");
    if (!response.ok) throw new Error(`VPS request failed (${response.status}).`);
    const type = response.headers.get("content-type") ?? "";
    if (!type.includes("application/json")) throw new Error("No VPS API at this address. /api works on Netlify only; this preview needs an HTTPS VPS address.");
    return response.json();
  }
  // Older VPS builds have no /rejections endpoint; show none instead of failing the whole read.
  const [status, config, rows, rejectRows] = await Promise.all([read("status"), read("config"), read("signals?limit=100"), read("rejections?limit=200").catch((e: unknown) => {
    if (e instanceof Error && e.message.startsWith("VPS API not found")) return [];
    throw e;
  })]);
  const heartbeat = heartbeatSchema.parse(status);
  const parsedConfig = configSchema.parse(config);
  const watchlist = parsedConfig.watchlist;
  const atrPeriod = parsedConfig.atr_period ?? 14;
  const signals = z.array(signalSchema).parse(rows).map(toSignal);
  const rejections = z.array(rejectionSchema).parse(rejectRows).map(toRejection);
  const c = parsedConfig, D = DEFAULT_TRADING, rr = c.reward_risk ?? DEFAULT_TRADING.tpFast;
  const trading: TradingSettings = { tpFast: c.tp_rr_fast ?? rr, tpSlow: c.tp_rr_slow ?? rr, slSpread: c.sl_add_spread ?? false,
    slBufferOn: c.sl_buffer_enabled ?? false, slBufferPct: c.sl_buffer_pct ?? DEFAULT_TRADING.slBufferPct,
    leginSize: c.legin_size_multiple ?? c.size_multiple ?? 2, legoutSize: c.legout_size_multiple ?? c.size_multiple ?? 2, legoutVolume: c.legout_volume ?? "gt",
    entrySpread: c.entry_add_spread ?? D.entrySpread, buffersOn: c.symbol_buffers_enabled ?? D.buffersOn,
    buffers: Object.fromEntries(Object.entries(c.symbol_buffers ?? {}).map(([k, b]) => [k, { entry: b.entry ?? 0, sl: b.sl ?? 0 }])),
    autoPadSl: c.sl_auto_pad_min ?? D.autoPadSl, freshZone: c.fresh_zone_filter ?? D.freshZone, legoutRule: c.legout_rule ?? D.legoutRule,
    ttlOn: c.order_ttl_enabled ?? D.ttlOn, ttlCandles: c.order_ttl_candles ?? D.ttlCandles, ttlRunaway: c.order_ttl_runaway ?? D.ttlRunaway };
  return { heartbeat, watchlist, signals, atrPeriod, rejections, volumeLots: parsedConfig.volume_lots ?? null, trading };
}
/** Trades or failed setups of the last `days` days (1–30), newest first. `complete` is false on a VPS build that
 *  predates the 30-day history and can only return its latest rows. */
export async function readHistory(base: string, key: string, kind: "signals", days: number, signal: AbortSignal): Promise<{ rows: DisplaySignal[]; complete: boolean }>;
export async function readHistory(base: string, key: string, kind: "rejections", days: number, signal: AbortSignal): Promise<{ rows: DisplayRejection[]; complete: boolean }>;
export async function readHistory(base: string, key: string, kind: "signals" | "rejections", days: number, signal: AbortSignal) {
  const root = apiBase(base, window.location.origin);
  const response = await fetch(`${root}${kind}?days=${Math.min(HISTORY_DAYS, Math.max(1, Math.round(days)))}&limit=50000`, { headers: { "X-API-Key": key.trim() }, signal, cache: "no-store", credentials: "omit", redirect: "error" });
  if (response.status === 401) throw new Error("API key rejected.");
  if (response.status === 404) throw new Error("History needs the latest VPS version. Run git pull and docker compose up -d --build on the VPS.");
  if (!response.ok) throw new Error(`History request failed (${response.status}).`);
  const data: unknown = await response.json();
  if (kind === "rejections") return { rows: z.array(rejectionSchema).parse(data).map(toRejection), complete: true };
  const parsed = z.array(signalSchema).parse(data);
  return { rows: parsed.map(toSignal), complete: parsed.every((r) => r.order_id !== undefined) };
}
const SUPPORTED = new Set(["S1","S5","S10","S15","S30","S45","M1","M2","M3","M4","M5","M10","M15","M30","M45","M75","M125","H1","H2","H4","H12","D1","W1","MN1"]);
/** "15 SEC" -> "S15", "1 HR" -> "H1"; null when the VPS engine cannot scan that timeframe. */
export function timeframeCode(label: string): string | null {
  if (label.trim() === "1 MN") return "MN1";
  const m = /^(\d+) (SEC|MIN|HR|D|WK|W)$/.exec(label.trim());
  if (!m) return null;
  const unit: Record<string, string> = { SEC: "S", MIN: "M", HR: "H", D: "D", WK: "W", W: "W" };
  const code = `${unit[m[2] ?? ""]}${m[1]}`;
  return SUPPORTED.has(code) ? code : null;
}
export async function saveWatchlist(base: string, key: string, watchlist: Record<string, string[]>) {
  const root = apiBase(base, window.location.origin);
  const body: Record<string, string[]> = {};
  for (const [sym, labels] of Object.entries(watchlist)) {
    const codes = labels.map(timeframeCode).filter((c): c is string => !!c);
    if (codes.length) body[sym] = codes;
  }
  if (!Object.keys(body).length) throw new Error("Pick at least one ticker with a timeframe.");
  const response = await fetch(root + "config/watchlist", {
    method: "PUT", headers: { "X-API-Key": key.trim(), "Content-Type": "application/json" },
    body: JSON.stringify({ watchlist: body }), credentials: "omit", redirect: "error",
  });
  if (response.status === 401) throw new Error("API key rejected.");
  if (response.status === 404 || response.status === 405) throw new Error("Your VPS is on an older version. Run git pull and docker compose up -d --build on the VPS.");
  if (!response.ok) {
    const detail = await response.json().catch(() => null) as { detail?: string } | null;
    throw new Error(detail?.detail ?? `Save failed (${response.status}).`);
  }
  return body;
}

export async function saveAtrPeriod(base: string, key: string, atrPeriod: number) {
  const root = apiBase(base, window.location.origin);
  const response = await fetch(root + "config/atr", {
    method: "PUT", headers: { "X-API-Key": key.trim(), "Content-Type": "application/json" },
    body: JSON.stringify({ atr_period: atrPeriod }), credentials: "omit", redirect: "error",
  });
  if (response.status === 401) throw new Error("API key rejected.");
  if (response.status === 404 || response.status === 405) throw new Error("Your VPS is on an older version. Run git pull and docker compose up -d --build api on the VPS.");
  if (!response.ok) throw new Error(`Save failed (${response.status}).`);
}

/** Trade size per order in lots; the VPS applies it to the next order without restarting. */
export async function saveVolume(base: string, key: string, lots: number) {
  if (!Number.isFinite(lots) || lots < 0.01 || lots > 100) throw new Error("Trade size must be between 0.01 and 100 lots.");
  const root = apiBase(base, window.location.origin);
  const response = await fetch(root + "config/volume", {
    method: "PUT", headers: { "X-API-Key": key.trim(), "Content-Type": "application/json" },
    body: JSON.stringify({ volume_lots: Math.round(lots * 100) / 100 }), credentials: "omit", redirect: "error",
  });
  if (response.status === 401) throw new Error("API key rejected.");
  if (response.status === 404 || response.status === 405) throw new Error("Your VPS is on an older version. Run git pull and docker compose up -d --build on the VPS.");
  if (!response.ok) throw new Error(`Save failed (${response.status}).`);
}

/** Save TP multiples, SL spread/buffer and size/volume rules; the VPS applies them to the next setup without restarting. */
export async function saveTrading(base: string, key: string, t: TradingSettings) {
  const root = apiBase(base, window.location.origin);
  const settings = { tp_rr_fast: t.tpFast, tp_rr_slow: t.tpSlow, sl_add_spread: t.slSpread, sl_buffer_enabled: t.slBufferOn,
    sl_buffer_pct: t.slBufferPct, legin_size_multiple: t.leginSize, legout_size_multiple: t.legoutSize, legout_volume: t.legoutVolume,
    entry_add_spread: t.entrySpread, symbol_buffers_enabled: t.buffersOn, symbol_buffers: t.buffers, sl_auto_pad_min: t.autoPadSl,
    fresh_zone_filter: t.freshZone, legout_rule: t.legoutRule, order_ttl_enabled: t.ttlOn, order_ttl_candles: Math.round(t.ttlCandles), order_ttl_runaway: t.ttlRunaway };
  const response = await fetch(root + "config/trading", {
    method: "PUT", headers: { "X-API-Key": key.trim(), "Content-Type": "application/json" },
    body: JSON.stringify({ settings }), credentials: "omit", redirect: "error",
  });
  if (response.status === 401) throw new Error("API key rejected.");
  if (response.status === 404 || response.status === 405) throw new Error("Your VPS is on an older version. Run git pull and docker compose up -d --build on the VPS.");
  if (!response.ok) {
    const detail = await response.json().catch(() => null) as { detail?: string } | null;
    throw new Error(detail?.detail ?? `Save failed (${response.status}).`);
  }
}

/** Seconds in a dashboard timeframe label ("15 SEC" -> 15, "1 HR" -> 3600). */
export function timeframeSeconds(label: string): number {
  if (label.trim() === "1 MN") return 2592000;
  const m = /^(\d+) (SEC|MIN|HR|D|WK|W)$/.exec(label.trim());
  if (!m) return 300;
  const mult: Record<string, number> = { SEC: 1, MIN: 60, HR: 3600, D: 86400, WK: 604800, W: 604800 };
  return Number(m[1]) * (mult[m[2] ?? ""] ?? 60);
}
