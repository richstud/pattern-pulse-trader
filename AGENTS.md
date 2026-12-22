<!-- LOVABLE:BEGIN -->
> [!IMPORTANT]
> This project is connected to [Lovable](https://lovable.dev). Avoid rewriting
> published git history — force pushing, or rebasing/amending/squashing commits
> that are already pushed — as it rewrites history on Lovable's side and the
> user will likely lose their project history.
>
> Commits you push to the connected branch sync back to Lovable and show up in
> the editor, so keep the branch in a working state.

## What Lovable manages

Rules outside this block are the project's own. Change the pieces below in
Lovable, not by hand. With the [Lovable MCP](https://mcp.lovable.dev)
connected, `send_message` asks Lovable to do it; otherwise ask the user to
use the editor.

- **Database.** Do not add or edit `supabase/migrations/` or `drizzle/`.
  Ask Lovable to change the schema.
- **Generated files.** Do not edit a file whose header says it is automatically
  generated.
- **AI gateway.** Keep model calls on Lovable's gateway, and keep
  `LOVABLE_API_KEY` out of browser code.
- **Connectors.** Lovable provides native connectors. `list_connectors` shows
  which are enabled; `add_connector` only returns the dashboard link. When a
  connector is enabled, calls go through the connector gateway and need
  `LOVABLE_API_KEY`. When Lovable does not provide one, users can bring their
  own key and store it in Secrets.
- **Secrets.** Lovable manages them. Do not put secret values in the repo.
<!-- LOVABLE:END -->

- Pattern rules live in src/lib/patterns.ts (pure, tested); the in-browser scanner and the VPS scanner.py template must stay in sync — same rules, two runtimes.
- VPS backend lives in vps/ (Docker Compose: Postgres + FastAPI + Twisted cTrader engine); vps/app/patterns.py must mirror src/lib/patterns.ts. Netlify serves static files only and proxies /api/* to the VPS via netlify.toml — no Netlify Functions, to keep all compute on the VPS.
- Dashboard VPS reads use the browser-only adapter in src/lib/vps-feed.ts; require HTTPS from HTTPS pages and derive watchlists and order states from the VPS without inventing candles or fills because the current API exposes no candle stream.
- Keep connection persistence and retry lifecycle in src/lib/vps-connection.ts; restore storage only after hydration and save only successful connections so invalid keys do not replace remembered credentials.
- Scanner cells show a pattern only for SIGNAL_MAX_AGE_MS (src/lib/vps-connection.ts) after the signal time; older signals stay in the Signals table but the cell reverts to SCANNING, so stale patterns never look current.
- Setups that pass Legin + Boring but fail a later rule are recorded as rejections (evaluateAt in patterns.ts / evaluate in patterns.py, rejections table, GET /rejections) and shown in the Detected Trades tab, so failed detections are explainable; the dashboard treats a missing /rejections endpoint as empty for older VPS builds.
- Keep broker-unit sizing, precision/stop validation and acknowledgement decoding in vps/app/orders.py; never increase configured lots or retry uncertain submissions automatically, and move entry/stop prices only through settings the user ticked (spread, per-ticker buffers, broker-minimum stop widening in widen_stop), because those actions change trading risk or can create duplicate orders.
- Mark orders accepted/filled only on explicit cTrader execution events with a broker order ID; preserve rejection reasons and mark lost confirmations unknown so a transport response is never presented as a trade.
- Scanner cells return to green SCANNING as soon as a signal has a final broker answer (BROKER_FINAL_STATUSES in src/lib/vps-connection.ts), so finished orders never look like live setups.
- Live PnL: engine reconciles positions and marks them to the latest tick into the positions table (vps/app/positions.py, GET /positions); the dashboard polls it every second and labels PnL as quote currency because the engine does no account-currency conversion.
- Trade size (volume_lots) is applied by the engine without restart (LIVE_KEYS in engine.watch_config); other config changes still restart it.
- Order levels (orderLevels / order_levels) and TradingView-style Wilder ATR (atrSeries / atr_series) live in the pattern modules of both runtimes; trade settings are saved via PUT /config/trading and are LIVE_KEYS so they apply without an engine restart.
- On cTrader socket disconnect, exit the engine process for Docker's restart policy instead of restarting the same Twisted service; retain unknown-order handling without retries to avoid duplicate trades.
- Optional trade rules are tick boxes whose defaults live in three places that must agree: DEFAULT_TRADING (src/lib/vps-feed.ts), cfg.get defaults in vps/app/patterns.py and vps/app/engine.py; never add them to vps/config.yaml, because the VPS copy has local edits and every change there blocks git pull.
- Per-ticker buffers are stored in each ticker's natural unit and converted by bufferUnit / buffer_unit (pattern modules, both runtimes) so the dashboard label and the engine maths cannot drift.
- Order expiry cancels only through an explicit broker ORDER_CANCELLED event; a refused cancel must never change the trade's status (engine.cancel_order / handle_order_message).
- Trade life (fill, exit, TP/SL reason, realised PnL) is written to the signals row from broker deals (record_fill / record_close, backfilled from deal history); history tabs load GET /signals|/rejections?days=N on demand, separate from the 5-second poll, and only rejections are pruned (35 days) so trades are never deleted.
