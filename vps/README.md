# LBL Scanner - VPS package

Everything runs on the VPS: Postgres database, FastAPI (port 8000), cTrader engine.
The dashboard on Netlify calls `https://<site>.netlify.app/api/*`, which Netlify forwards to this VPS.

## Setup (Ubuntu 24.04)
```bash
sudo apt update && sudo apt install -y docker.io docker-compose-v2
sudo systemctl enable --now docker
# copy this folder to /opt/lbl, then:
cd /opt/lbl && cp .env.example .env && nano .env   # fill credentials
nano config.yaml                                    # symbols + timeframes
./run.sh
docker compose logs -f engine                       # expect "ready: XAUUSD, ..."
curl -H "X-API-Key: <API_KEY>" http://localhost:8000/status
sudo ufw allow 22 && sudo ufw allow 8000 && sudo ufw enable
```

## Safety
- `CTRADER_ENV=demo` + `AUTO_EXECUTE=false` first: signals are only logged.
- Then `AUTO_EXECUTE=true` on demo. Live = `CTRADER_ENV=live` + live account id + token with trading scope.
- Placing orders needs a token with the "Account info and trading" scope.
- Access tokens expire (~30 days); regenerate and update `.env`, then `docker compose restart engine`.
- Second timeframes (15/30/45 SEC) are not supported yet.

## Watchlist from the dashboard
Pick tickers/timeframes in "Symbols & Timeframes" and press **Save & apply to VPS**. The API writes `config.yaml` (shared with the engine) and the engine restarts itself within seconds. First time only: `git pull && docker compose up -d --build`.

## Automatic connection recovery
- On either a clean or unexpected cTrader socket disconnect, the engine marks scanning offline, clears unfinished bars/quotes, records unconfirmed orders as `UNKNOWN`, and exits with code 1. Docker's existing `restart: unless-stopped` policy starts a fresh engine/client automatically; no in-process reconnect is attempted.
- Recovery timing depends on Docker restart backoff, network availability, broker authorization and history warm-up. It cannot guarantee uninterrupted ticks or repair expired credentials. Broker-held orders/positions are not cancelled or resubmitted by this recovery.
- After restart, minute-based history is seeded again; second-based feeds must collect fresh bars. A manually stopped container stays stopped.
- Deploy this engine-only update using `cd /opt/trading-bot`, `git pull`, `cd vps`, then `docker compose up -d --build engine`. Back up local `config.yaml` edits first if Git reports a conflict. Check `docker compose logs --tail=80 engine` for authorization, tick subscription and history seeding; `docker compose ps engine` shows container state.

## Trade size and live PnL
- `PUT /config/volume` (dashboard: Symbols & Timeframes → Trade size) sets `volume_lots`; the engine applies it to the next order without restarting. Broker min/step are still enforced and size is never raised.
- The engine reconciles open positions with cTrader every 5 s (and right after fills) and writes them to the `positions` table every second, marked to the latest tick (BUY at bid, SELL at ask). `GET /positions` serves them; PnL is in each symbol's quote currency, plus swap and commission.
- `MN1` (monthly) is supported; its bars follow calendar months.

## Broker order validation and status
- Volume is calculated in the broker's native cents using `lotSize`, rounded **down** to `stepVolume`, and checked against `minVolume`/`maxVolume`. Below-minimum orders are rejected locally; configured lots are never automatically increased.
- Zero-width boring zones are rejected by both detectors. Orders are also checked after broker precision rounding, against recent bid/ask and the symbol's published stop/target distances. Invalid entries are not moved and stops are not widened.
- `SUBMITTING` means awaiting confirmation. `ACCEPTED` requires a broker order ID; `FILLED`/`PARTIALLY_FILLED` require the corresponding broker event and do not mean the position is still open. Rejection notes contain the broker error or the local validation reason.
- Timeouts/disconnections become `UNKNOWN`, not `SENT` or `REJECTED`, because an order might have reached the broker. Never automatically retry these; check cTrader first. Old unconfirmed `SENT` records become `UNKNOWN` on engine restart, without resubmitting them.
- Detailed engine logs include submitted volume, prices, signal ID and broker order ID. Original signal prices remain the detected zone, while logs show broker-rounded submitted prices.

Update this order-fix release from the repository root (back up local `vps/config.yaml` changes before pulling if Git reports a conflict):
```bash
cd /opt/trading-bot
git pull
cd vps
docker compose up -d --build engine
docker compose logs -f engine
```
Press Ctrl+C to leave the logs; the engine keeps running. This release changes the engine only, so the API does not need rebuilding if its existing `/rejections` update is already deployed.

Offline regression tests (from `vps/`, with `requirements.txt` installed):
```bash
python -m unittest app.test_orders app.test_engine_orders app.test_positions -v
```
Tests use real protocol messages with fake broker transport/storage; they do not place trades.

## Tick-box rules, order expiry and 30-day history

This release changes the API, the engine and the database columns, so rebuild every service:

```bash
cd /opt/trading-bot && git pull && cd vps && docker compose up -d --build && docker compose logs --tail=80 engine
```

New optional settings are saved from the dashboard (Rules tab) into `config.yaml` and apply without a restart. With no
saved value the engine uses: spread on entry off, spread on stop off, per-ticker buffers on (all 0), widen stop to broker
minimum on, fresh zone filter on, leg-out momentum rule on, order expiry on (6 candles, 1.5R runaway).
Order expiry also applies to limit orders that were already working before the update.
Failed setups older than 35 days are deleted hourly; trades are kept.
