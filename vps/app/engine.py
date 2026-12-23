"""cTrader Open API engine: auth -> load symbols -> seed history once -> build every timeframe from
live ticks -> detect on bar close -> (optional) LIMIT order. No trendbar polling while running.
Runs under Twisted. Signals and status are written to Postgres for the API/dashboard."""
import os, time, logging, yaml
from twisted.internet import reactor, task
from ctrader_open_api import Client, Protobuf, TcpProtocol, EndPoints
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAApplicationAuthReq, ProtoOAAccountAuthReq, ProtoOASymbolsListReq,
    ProtoOASymbolByIdReq, ProtoOAGetTrendbarsReq, ProtoOANewOrderReq, ProtoOAErrorRes,
    ProtoOAGetAccountListByAccessTokenReq, ProtoOASubscribeSpotsReq, ProtoOASpotEvent,
    ProtoOAOrderErrorEvent, ProtoOAExecutionEvent, ProtoOAReconcileReq, ProtoOACancelOrderReq,
    ProtoOADealListReq, ProtoOAAmendPositionSLTPReq)
from ctrader_open_api.messages.OpenApiModelMessages_pb2 import (
    ProtoOATrendbarPeriod, ProtoOAOrderType, ProtoOATradeSide, ProtoOAPositionStatus)
from . import db
from .patterns import evaluate, MAX_BORING, MAX_LEGOUT
from .orders import (order_volume, order_prices, order_outcome, widen_stop, fallback_min_stop, position_fallback_sl,
                     expiry_reason, fill_details, close_details, exit_reason)
from .positions import floating_pnl, position_rows, bar_start, bar_end

os.makedirs("logs", exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s",
                    handlers=[logging.StreamHandler(), logging.FileHandler("logs/engine.log")])
log = logging.getLogger("engine")

CFG = yaml.safe_load(open("config.yaml"))
CFG_MTIME = os.path.getmtime("config.yaml")

LIVE_KEYS = ("volume_lots", "reward_risk", "tp_rr_fast", "tp_rr_slow", "sl_add_spread", "sl_buffer_enabled",
             "sl_buffer_pct", "legin_size_multiple", "legout_size_multiple", "legout_volume", "entry_add_spread",
             "symbol_buffers_enabled", "symbol_buffers", "sl_auto_pad_min", "fresh_zone_filter", "legout_rule",
             "order_ttl_enabled", "order_ttl_candles", "order_ttl_runaway")  # applied without a restart
RUNAWAY_R = 1.5    # cancel an unfilled limit once price runs this many R away from its closest approach

def watch_config():
    """Apply a new trade size in place; restart (Docker brings the engine back) for scan changes."""
    global CFG_MTIME
    if os.path.getmtime("config.yaml") == CFG_MTIME:
        return
    CFG_MTIME = os.path.getmtime("config.yaml")
    new = yaml.safe_load(open("config.yaml"))
    if {k: v for k, v in new.items() if k not in LIVE_KEYS} == {k: v for k, v in CFG.items() if k not in LIVE_KEYS}:
        for k in LIVE_KEYS:
            if k in new:
                CFG[k] = new[k]
        log.info("trade settings updated (lots=%s, applies to the next setup)", CFG.get("volume_lots"))
        return
    log.info("config.yaml changed - restarting engine to apply new watchlist")
    reactor.stop()
    os._exit(0)
ENV = os.environ.get("CTRADER_ENV", "demo").lower()
HOST = EndPoints.PROTOBUF_LIVE_HOST if ENV == "live" else EndPoints.PROTOBUF_DEMO_HOST
ACC = int(os.environ["CTRADER_ACCOUNT_ID"])
AUTO = os.environ.get("AUTO_EXECUTE", "false").lower() == "true"

NATIVE = {"M1": 1, "M2": 2, "M3": 3, "M4": 4, "M5": 5, "M10": 10, "M15": 15, "M30": 30,
          "H1": 60, "H4": 240, "H12": 720, "D1": 1440, "W1": 10080, "MN1": 43200}  # MN1 bars follow calendar months
CUSTOM = {"M45": 45, "M75": 75, "M125": 125, "H2": 120}  # built from M1 bars
SECONDS = {"S1": 1, "S5": 5, "S10": 10, "S15": 15, "S30": 30, "S45": 45}
# Every timeframe (seconds and minutes) is built live from ticks; length in seconds.
TF_SECS = {**SECONDS, **{k: v * 60 for k, v in NATIVE.items()}, **{k: v * 60 for k, v in CUSTOM.items()}}
SEED_BASE = {"M45": "M15", "M75": "M15", "M125": "M5", "H2": "H1"}  # native period used to seed custom TFs
SEED_BARS = max(40, int(CFG.get("atr_period", 14)) + 20)  # closed bars seeded once per minute timeframe (enough for ATR)
tick_bars = {}     # (sym, tf) -> list of closed bars (in memory, newest last)
cur_bar = {}       # (sym, tf) -> bar being built
last_px = {}       # sym -> last bid
quotes = {}        # sym -> separately timestamped bid/ask (for order validation only)
pending_orders = {}  # clientMsgId -> signal id; never automatically retry an uncertain submission
by_symbol_id = {}  # symbolId -> name (watchlist symbols)
all_names = {}     # symbolId -> name (every account symbol, for positions)
open_positions = {}  # positionId -> broker position snapshot
reconciled = False   # open_positions has been read from the broker at least once
order_notes = {}     # signal id -> extra note kept on the order (e.g. stop widened to broker minimum)
ttl_closest = {}     # order id -> price nearest the entry since tracking began (lowest ask BUY / highest bid SELL)
cancel_sent = {}     # order id -> time of the last cancel request
cancel_notes = {}    # order id -> reason shown once the broker confirms the cancel
cancel_failed = set()  # order ids the broker refused to cancel; never asked again
sl_amend_sent = {}   # position id -> time of last automatic missing-SL repair request
MAX_TICK_BARS = 200

client = Client(HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)
symbols = {}       # name -> {id, digits, lotSize}
ready = False
seed_queue = []    # startup history requests (sym, tf, req, mins, start), sent one at a time
PACE = 1.2         # seconds between seed requests (~50/min, under cTrader's history quota)
COOLDOWN = 6.0     # pause after a rate-limit reply before retrying
busy_until = 0.0   # no seed request is sent before this time (in-flight or cooling down)

# Broker names differ (e.g. Pepperstone uses NAS100 for US100). Tried in order.
ALIASES = {
    "US100": ["NAS100", "USTEC", "NDX100", "US100.cash", "NAS100.cash"],
    "US500": ["SPX500", "US500.cash", "SP500"],
    "US30": ["DJ30", "WS30", "US30.cash"],
    "GER40": ["GER30", "DE40", "GER40.cash"],
    "UK100": ["UK100.cash", "FTSE100"],
    "XAUUSD": ["GOLD"], "XAGUSD": ["SILVER"],
    "USOIL": ["SpotCrude", "WTI", "XTIUSD"], "UKOIL": ["SpotBrent", "BRENT", "XBRUSD"],
}

def norm(n):
    return n.upper().replace(".CASH", "").replace(".", "").replace("_", "").replace("-", "")

def resolve(wanted, available):
    """Map each configured name to the broker's real symbol name, or None."""
    exact = {a: a for a in available}
    by_norm = {}
    for a in available:
        by_norm.setdefault(norm(a), a)
    out = {}
    for w in wanted:
        hit = None
        for cand in [w] + ALIASES.get(w.upper(), []):
            hit = exact.get(cand) or by_norm.get(norm(cand))
            if hit:
                break
        out[w] = hit
    return out

def beat(ok, detail=""):
    try:
        with db.conn() as c:
            c.execute("""insert into heartbeat (id, updated_at, connected, env, account_id, detail)
                values (1, now(), %s, %s, %s, %s) on conflict (id) do update set
                updated_at=now(), connected=excluded.connected, env=excluded.env,
                account_id=excluded.account_id, detail=excluded.detail""", (ok, ENV, str(ACC), detail))
    except Exception as e:
        log.warning("heartbeat failed: %s", e)

def send(req):
    d = client.send(req)
    def failed(f):
        log.error("request failed: %s", f.getErrorMessage())
        return f  # preserve the failure for the caller's retry/error handler
    d.addErrback(failed)
    return d

def check(msg):
    m = Protobuf.extract(msg)
    if isinstance(m, ProtoOAErrorRes):
        raise RuntimeError(f"{m.errorCode}: {m.description}")
    return m

def on_connected(_):
    log.info("connected to %s (%s)", HOST, ENV)
    r = ProtoOAApplicationAuthReq(clientId=os.environ["CTRADER_CLIENT_ID"],
                                  clientSecret=os.environ["CTRADER_CLIENT_SECRET"])
    send(r).addCallback(lambda m: (check(m), account_auth()))

def account_auth():
    # CTRADER_ACCOUNT_ID may be the login shown in cTrader (traderLogin) or the internal
    # ctidTraderAccountId. Ask cTrader which accounts this token can use and resolve it.
    global ACC
    token = os.environ["CTRADER_ACCESS_TOKEN"]
    def got(m):
        global ACC
        m = check(m)
        want_live = ENV == "live"
        accs = list(m.ctidTraderAccount)
        for a in accs:
            log.info("token account: login=%s ctid=%s %s", a.traderLogin, a.ctidTraderAccountId,
                     "LIVE" if a.isLive else "DEMO")
        log.info("token scope: %s", "trading" if m.permissionScope == 1 else "account info only")
        match = [a for a in accs if ACC in (a.traderLogin, a.ctidTraderAccountId)]
        if not match:
            msg = f"account {ACC} is not authorized for this token"
            log.error(msg); beat(False, msg); return
        a = match[0]
        if a.isLive != want_live:
            msg = f"account {ACC} is {'LIVE' if a.isLive else 'DEMO'} but CTRADER_ENV={ENV}"
            log.error(msg); beat(False, msg); return
        ACC = a.ctidTraderAccountId
        log.info("using ctidTraderAccountId=%s (login %s)", ACC, a.traderLogin)
        r = ProtoOAAccountAuthReq(ctidTraderAccountId=ACC, accessToken=token)
        send(r).addCallback(lambda x: (check(x), log.info("account authorized"), load_symbols()))
    send(ProtoOAGetAccountListByAccessTokenReq(accessToken=token)).addCallback(got)

def load_symbols():
    def got(m):
        m = check(m)
        ids = {s.symbolName: s.symbolId for s in m.symbol}
        all_names.clear(); all_names.update({v: k for k, v in ids.items()})
        mapping = resolve(CFG["watchlist"], ids)
        found = {}
        for w, real in mapping.items():
            if real is None:
                log.warning("symbol not on this account: %s", w)
                continue
            if real != w:
                log.info("symbol %s -> broker name %s", w, real)
            found[w] = ids[real]
        req = ProtoOASymbolByIdReq(ctidTraderAccountId=ACC, symbolId=list(found.values()))
        send(req).addCallback(lambda d: got_details(d, found))
    send(ProtoOASymbolsListReq(ctidTraderAccountId=ACC)).addCallback(got)

def got_details(m, found):
    global ready
    m = check(m)
    by_id = {v: k for k, v in found.items()}
    for s in m.symbol:
        symbols[by_id[s.symbolId]] = {"id": s.symbolId, "digits": s.digits,
            **{key: getattr(s, key) for key in ("lotSize", "minVolume", "maxVolume", "stepVolume",
                                               "slDistance", "tpDistance", "distanceSetIn")}}
    ready = True
    by_symbol_id.clear()
    by_symbol_id.update({v["id"]: k for k, v in symbols.items()})
    r = ProtoOASubscribeSpotsReq(ctidTraderAccountId=ACC, symbolId=[v["id"] for v in symbols.values()])
    send(r).addCallback(lambda x: (check(x), log.info("live ticks subscribed: %s", ", ".join(symbols))))
    queue_seeds()
    beat(True, f"{len(symbols)} symbols, auto_execute={AUTO}")
    log.info("ready: %s", ", ".join(symbols))

def on_disconnected(_, reason):
    """Exit on socket loss; Docker restarts a fresh client instead of reusing its service."""
    global ready
    ready = False
    seed_queue.clear()
    cur_bar.clear()
    quotes.clear()
    log.warning("disconnected: %s - exiting for automatic Docker restart", reason)
    try:
        beat(False, f"disconnected: {reason}; restarting engine automatically")
        for sig_id in list(pending_orders.values()):
            try:
                update_order(sig_id, "unknown", "Connection lost before broker confirmation; check cTrader before retrying")
            except Exception:
                log.exception("Could not record lost confirmation for signal %s; startup will reconcile it", sig_id)
    finally:
        pending_orders.clear()
        # SystemExit inside a Twisted callback can be swallowed. Terminate the actual
        # process so restart: unless-stopped starts a fresh reactor/client. The startup
        # database sweep also marks unconfirmed submissions unknown; it never resends.
        os._exit(1)

def to_bars(m, digits_scale=100000):
    out = []
    for b in m.trendbar:
        low = b.low / digits_scale
        out.append({"t": b.utcTimestampInMinutes * 60000, "o": low + b.deltaOpen / digits_scale,
                    "h": low + b.deltaHigh / digits_scale, "l": low,
                    "c": low + b.deltaClose / digits_scale, "v": b.volume})
    return out

def aggregate(bars, minutes):
    groups = {}
    for b in bars:
        k = (b["t"] // 60000) // minutes * minutes * 60000
        g = groups.get(k)
        if not g:
            groups[k] = dict(b, t=k)
        else:
            g["h"], g["l"] = max(g["h"], b["h"]), min(g["l"], b["l"])
            g["c"], g["v"] = b["c"], g["v"] + b["v"]
    return [groups[k] for k in sorted(groups)]

def queue_seeds():
    """Queue one history download per minute timeframe so ATR works immediately after a restart."""
    seed_queue.clear()
    now = int(time.time() * 1000)
    for sym, tfs in CFG["watchlist"].items():
        if sym not in symbols:
            continue
        for tf in tfs:
            secs = TF_SECS.get(tf)
            if not secs or tf in SECONDS or len(tick_bars.get((sym, tf), [])) >= SEED_BARS:
                continue
            mins = secs // 60
            base = tf if tf in NATIVE else SEED_BASE.get(tf, "M1")
            start = bar_start(tf, secs, now)  # start of the open bar
            req = ProtoOAGetTrendbarsReq(ctidTraderAccountId=ACC, symbolId=symbols[sym]["id"],
                period=ProtoOATrendbarPeriod.Value(base),
                fromTimestamp=start - secs * 1000 * SEED_BARS, toTimestamp=start)
            seed_queue.append((sym, tf, req, mins, start, base == tf))
    log.info("seeding history for %d feeds (one-time, ~%ds)", len(seed_queue), int(len(seed_queue) * PACE))

def drain():
    """Send one seed request at a time; on rate limit, cool down and retry the same item."""
    global busy_until
    if not ready or not seed_queue or time.time() < busy_until:
        return
    item = seed_queue.pop(0)
    sym, tf, req, mins, start, native = item
    busy_until = time.time() + 30  # held until the reply arrives
    def ok(m):
        global busy_until
        try:
            res = check(m)
        except RuntimeError as e:
            if "BLOCKED_PAYLOAD_TYPE" in str(e) or "rate" in str(e).lower():
                log.warning("history throttled on %s %s - pausing %.0fs", sym, tf, COOLDOWN)
                seed_queue.insert(0, item)
                busy_until = time.time() + COOLDOWN
            else:
                log.error("history %s %s: %s", sym, tf, e)
                busy_until = time.time() + PACE
            return
        busy_until = time.time() + PACE
        bars = to_bars(res)
        if not native:
            bars = aggregate(bars, mins)
        seed(sym, tf, [b for b in bars if b["t"] < start])
        if not seed_queue:
            log.info("history seeded - running 100%% on live ticks")
    def fail(f):
        global busy_until
        seed_queue.insert(0, item)
        busy_until = time.time() + COOLDOWN
    send(req).addCallbacks(ok, fail)

def seed(sym, tf, bars):
    """Put downloaded history before any bars already built from ticks. No scan: old setups are stale."""
    key = (sym, tf)
    live = tick_bars.get(key, [])
    first = live[0]["t"] if live else float("inf")
    merged = [b for b in bars if b["t"] < first] + live
    tick_bars[key] = merged[-MAX_TICK_BARS:]

def on_tick(sym, price, ts_ms):
    """Feed one tick into every timeframe bar for this symbol."""
    for tf in CFG["watchlist"].get(sym, []):
        secs = TF_SECS.get(tf)
        if not secs:
            continue
        key = (sym, tf)
        start = bar_start(tf, secs, ts_ms)
        b = cur_bar.get(key)
        if b and b["t"] != start:
            close_bar(key)
            b = None
        if not b:
            cur_bar[key] = {"t": start, "o": price, "h": price, "l": price, "c": price, "v": 1}
        else:
            b["h"], b["l"], b["c"] = max(b["h"], price), min(b["l"], price), price
            b["v"] += 1  # tick count used as volume (cTrader trendbar volume is also tick volume)

def close_bar(key):
    b = cur_bar.pop(key, None)
    if not b:
        return
    lst = tick_bars.setdefault(key, [])
    if lst and lst[-1]["t"] >= b["t"]:
        return
    lst.append(b)
    del lst[:-MAX_TICK_BARS]
    try:
        scan_bars(key[0], key[1], lst)
    except Exception as e:
        log.exception("scan %s %s failed: %s", key[0], key[1], e)

def flush_bars():
    """Close bars whose time has passed even if no new tick arrived."""
    now = int(time.time() * 1000)
    for key, b in list(cur_bar.items()):
        if now >= bar_end(key[1], TF_SECS[key[1]], b["t"]):
            close_bar(key)

def on_message(_, msg):
    if msg.payloadType in (ProtoOAExecutionEvent().payloadType, ProtoOAOrderErrorEvent().payloadType):
        handle_order_message(msg)
        if msg.payloadType == ProtoOAExecutionEvent().payloadType:
            reactor.callLater(0.5, reconcile)  # fills/closes change open positions
        return
    if msg.payloadType != ProtoOASpotEvent().payloadType:
        return
    m = Protobuf.extract(msg)
    sym = by_symbol_id.get(m.symbolId)
    if not sym:
        return
    q = quotes.setdefault(sym, {})
    for field in ("bid", "ask"):
        if m.HasField(field):
            q[field] = getattr(m, field) / 100000
            q[field + "_time"] = time.time()
    if "bid_time" in q and "ask_time" in q:
        q["time"] = min(q["bid_time"], q["ask_time"])
    if m.HasField("bid"):
        last_px[sym] = m.bid / 100000
    if sym in last_px:
        ts = m.timestamp if m.HasField("timestamp") and m.timestamp else int(time.time() * 1000)
        on_tick(sym, last_px[sym], ts)

def scan_bars(sym, tf, bars):
    if len(bars) < CFG["atr_period"] + 5:
        return
    # only setups decided on the last closed bar (base 1..3, legout 1..3)
    last = len(bars) - 1
    for i in range(last - 1, max(0, last - MAX_BORING - MAX_LEGOUT - 2), -1):
        q = quotes.get(sym) or {}
        spread = q["ask"] - q["bid"] if "ask" in q and "bid" in q else 0.0
        r = evaluate(bars, i, CFG, spread, TF_SECS.get(tf), sym)
        if not r or r["end_index"] != last:
            continue
        if r["ok"]:
            save(sym, tf, r)
            break
        save_rejection(sym, tf, r)

def save_rejection(sym, tf, r):
    with db.conn() as c:
        c.execute("""insert into rejections (symbol,timeframe,legin_ts,end_ts,boring_count,legout_count,
            tr_legin,atr_legin,reason) values (%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing""",
            (sym, tf, r["legin_ts"], r["end_ts"], r["boring_count"], r["legout_count"],
             r["tr_legin"], r["atr_legin"], r["reason"]))
    log.info("REJECTED %s %s %s", sym, tf, r["reason"])

def save(sym, tf, s):
    with db.conn() as c:
        row = c.execute("""insert into signals (symbol,timeframe,code,side,boring_high,boring_low,
            limit_price,sl,tp,base_ts,status) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            on conflict do nothing returning id""",
            (sym, tf, s["code"], s["side"], s["boring_high"], s["boring_low"], s["limit"],
             s["sl"], s["tp"], s["base_ts"], "pending" if AUTO else "detected")).fetchone()
    if not row:
        return
    log.info("SIGNAL %s %s %s limit=%s sl=%s tp=%s", sym, tf, s["code"], s["limit"], s["sl"], s["tp"])
    if AUTO:
        place(row[0], sym, s)

def update_order(sig_id, status, note, order_id=None):
    if status == "cancelled" and order_id in cancel_notes:
        note = cancel_notes.pop(order_id)
    if sig_id in order_notes and status in ("submitting", "accepted", "filled", "partially_filled"):
        note = f"{note} · {order_notes[sig_id]}"
    if status not in ("submitting", "accepted"):
        order_notes.pop(sig_id, None)
    if order_id and status in ("accepted", "filled", "partially_filled"):
        note = f"{note} · Broker order #{order_id}"
    with db.conn() as c:
        # A late timeout/unrecognized reply must not overwrite a confirmed broker event.
        guard = " and status in ('pending','submitting','unknown')" if status == "unknown" else ""
        result = c.execute("update signals set status=%s, note=%s, order_id=coalesce(%s,order_id) where id=%s" + guard,
                           (status, note, order_id, sig_id))
        if result.rowcount == 0:
            return
    log.info("order %s for signal %s broker_order=%s %s", status, sig_id, order_id or "-", note)

def handle_order_message(msg, sig_id=None):
    m = Protobuf.extract(msg)
    if hasattr(m, "ctidTraderAccountId") and m.HasField("ctidTraderAccountId") and m.ctidTraderAccountId != ACC:
        return
    if isinstance(m, (ProtoOAErrorRes, ProtoOAOrderErrorEvent)) and (msg.clientMsgId.startswith("TTL-") or (
            isinstance(m, ProtoOAOrderErrorEvent) and m.HasField("orderId") and str(m.orderId) in cancel_sent)):
        return  # a refused cancel must never mark the trade itself rejected; cancel_order records it
    if isinstance(m, ProtoOAExecutionEvent) and m.HasField("deal") and m.deal.HasField("closePositionDetail"):
        record_close(close_details(m.deal),
                     m.HasField("order") and m.order.orderType == ProtoOAOrderType.Value("STOP_LOSS_TAKE_PROFIT"),
                     not m.HasField("position") or m.position.positionStatus == ProtoOAPositionStatus.Value("POSITION_STATUS_CLOSED"))
        return
    if sig_id is None:
        sig_id = pending_orders.get(msg.clientMsgId)
    if sig_id is None and isinstance(m, ProtoOAExecutionEvent) and m.HasField("order"):
        order = m.order
        if order.clientOrderId.startswith("LBL-") and order.clientOrderId[4:].isdigit():
            sig_id = int(order.clientOrderId[4:])
    outcome = order_outcome(m)
    if sig_id is None and outcome and outcome[2]:
        with db.conn() as c:
            row = c.execute("select id from signals where order_id=%s", (outcome[2],)).fetchone()
        if row:
            sig_id = row[0]
    if sig_id is None:
        if outcome and outcome[0] == "rejected":
            log.warning("unmatched broker rejection: %s", outcome[1])
        return
    if outcome:
        update_order(sig_id, *outcome)
        pending_orders.pop(f"LBL-{sig_id}", None)
        if outcome[0] in ("filled", "partially_filled") and isinstance(m, ProtoOAExecutionEvent):
            record_fill(sig_id, fill_details(m))
    else:
        update_order(sig_id, "unknown", "No broker order acknowledgement; check cTrader before retrying")

def record_fill(sig_id, f):
    if not f:
        return
    with db.conn() as c:
        c.execute("""update signals set position_id=coalesce(%s, position_id), fill_price=coalesce(%s, fill_price),
            filled_at=coalesce(to_timestamp(%s::double precision / 1000), filled_at) where id=%s""",
                  (f["position_id"], f["price"], f["ts"], sig_id))

def record_close(d, protective=False, closed=True):
    """Save the exit of a scanner trade: price, time, TP/SL reason and realised PnL. Each closing deal counts once."""
    if not d:
        return
    tag = f",{d['deal_id']},"
    with db.conn() as c:
        row = c.execute("select id, side, sl, tp from signals where position_id=%s and position(%s in exit_deals)=0",
                        (d["position_id"], tag)).fetchone()
        if not row:
            return
        reason = exit_reason(row[1], d["price"], row[2], row[3], protective)
        c.execute("""update signals set exit_price=%s, exit_at=to_timestamp(%s::double precision / 1000), exit_reason=%s,
            pnl=coalesce(pnl, 0) + %s, exit_deals=exit_deals || %s,
            status=case when %s then 'closed' else status end where id=%s""",
                  (d["price"], d["ts"], reason, d["pnl"], tag, bool(closed), row[0]))
    log.info("CLOSED signal %s position %s %s pnl=%.2f", row[0], d["position_id"], reason, d["pnl"])

def set_note(sig_id, note):
    with db.conn() as c:
        c.execute("update signals set note=%s where id=%s", (note, sig_id))

def cancel_order(sig_id, order_id, reason):
    """Ask the broker to cancel a still-unfilled limit. Only an explicit ORDER_CANCELLED event changes the status."""
    cancel_sent[order_id] = time.time()
    cancel_notes[order_id] = reason
    log.info("cancelling order %s (signal %s): %s", order_id, sig_id, reason)
    def done(m):
        x = Protobuf.extract(m)
        if isinstance(x, (ProtoOAErrorRes, ProtoOAOrderErrorEvent)):
            cancel_failed.add(order_id)
            cancel_notes.pop(order_id, None)
            log.warning("cancel of order %s refused: %s: %s", order_id, x.errorCode, x.description)
            set_note(sig_id, f"{reason}, but the broker refused the cancel ({x.errorCode}); check cTrader")
            return
        handle_order_message(m, sig_id)
    def failed(f):
        log.warning("cancel of order %s not confirmed: %s", order_id, f.getErrorMessage())
        return None
    try:
        d = client.send(ProtoOACancelOrderReq(ctidTraderAccountId=ACC, orderId=int(order_id)),
                        clientMsgId=f"TTL-{sig_id}", responseTimeoutInSeconds=15)
        d.addCallback(done)
        d.addErrback(failed)
    except Exception as e:
        log.warning("cancel of order %s could not be sent: %s", order_id, e)

def check_ttl():
    """Order expiry (user-enabled): cancel limits unfilled after N candles, or once price has run away."""
    if not ready or not CFG.get("order_ttl_enabled", True):
        return
    candles = int(CFG.get("order_ttl_candles", 6))
    runaway = RUNAWAY_R if CFG.get("order_ttl_runaway", True) else None
    try:
        with db.conn() as c:
            rows = c.execute("""select id, symbol, timeframe, side, limit_price, sl, order_id,
                extract(epoch from now() - created_at) from signals
                where status='accepted' and order_id is not null""").fetchall()
    except Exception as e:
        log.warning("order expiry check failed: %s", e)
        return
    now, live = time.time(), set()
    for sig_id, sym, tf, side, limit, sl, order_id, age in rows:
        live.add(order_id)
        q = quotes.get(sym) or {}
        px = q.get("ask") if side == "BUY" else q.get("bid")
        if px is not None:
            old = ttl_closest.get(order_id)
            ttl_closest[order_id] = px if old is None else min(old, px) if side == "BUY" else max(old, px)
        reason = expiry_reason(side, abs(limit - sl), float(age), TF_SECS.get(tf), ttl_closest.get(order_id), q, now,
                               candles, runaway)
        if reason and order_id not in cancel_failed and now - cancel_sent.get(order_id, 0) > 60:
            cancel_order(sig_id, order_id, reason)
    for k in [k for k in ttl_closest if k not in live]:
        del ttl_closest[k]

def backfill_closes():
    """Exits that happened while the engine was offline: read the broker's deal history for filled scanner trades
    whose position is no longer open, and repair trades missing their position link via broker order ID."""
    if not ready or not reconciled:
        return
    try:
        with db.conn() as c:
            rows = c.execute("""select position_id, extract(epoch from coalesce(filled_at, created_at)) * 1000 from signals
                where status in ('filled','partially_filled') and position_id is not null
                and created_at > now() - interval '30 days'""").fetchall()
            unlinked = c.execute("""select id, order_id, extract(epoch from created_at) * 1000 from signals
                where status in ('accepted','filled','partially_filled') and order_id is not null and position_id is null
                and created_at > now() - interval '30 days'""").fetchall()
    except Exception as e:
        log.warning("exit backfill failed: %s", e)
        return
    missing = {pid: ts for pid, ts in rows if pid not in open_positions}
    by_order = {str(oid): (sid, ts) for sid, oid, ts in unlinked}
    if not missing and not by_order:
        return
    now = int(time.time() * 1000)
    earliest = min([*missing.values(), *(ts for _, ts in by_order.values())])
    start = max(int(earliest) - 60000, now - 7 * 86400 * 1000 + 60000)  # broker allows one week per request
    def got(m):
        try:
            res = check(m)
        except RuntimeError as e:
            log.warning("deal history failed: %s", e); return
        for deal in res.deal:
            oid = str(deal.orderId) if deal.orderId else None
            if oid and oid in by_order and deal.positionId:
                sig_id, _ = by_order.pop(oid)
                pid = str(deal.positionId)
                price = deal.executionPrice if deal.HasField("executionPrice") else None
                ts = deal.executionTimestamp or None
                with db.conn() as c:
                    c.execute("""update signals set position_id=coalesce(%s, position_id),
                        fill_price=coalesce(%s, fill_price),
                        filled_at=coalesce(to_timestamp(%s::double precision / 1000), filled_at),
                        status=case when status='accepted' then 'filled' else status end where id=%s""",
                        (pid, price, ts, sig_id))
                log.info("backfilled fill link signal=%s order=%s position=%s", sig_id, oid, pid)
                if pid not in open_positions:
                    missing[pid] = ts or now
        for deal in res.deal:
            if str(deal.positionId) in missing:
                record_close(close_details(deal))
    send(ProtoOADealListReq(ctidTraderAccountId=ACC, fromTimestamp=start, toTimestamp=now, maxRows=1000)).addCallbacks(got, lambda f: None)

def prune_history():
    try:
        n = db.prune()
        if n:
            log.info("removed %d failed setups older than %d days", n, db.PRUNE_DAYS)
    except Exception as e:
        log.warning("history cleanup failed: %s", e)

def place(sig_id, sym, s):
    widened = None
    try:
        info = symbols[sym]
        vol = order_volume(CFG["volume_lots"], info)
        s, fallback = fallback_min_stop(s, info, float(CFG.get("reward_risk", 2)))
        if fallback:
            widened = fallback
        elif CFG.get("sl_auto_pad_min", True):
            s, widened = widen_stop(s, info)
        entry, sl, tp = order_prices(s, info, quotes.get(sym), time.time())
        req = ProtoOANewOrderReq(ctidTraderAccountId=ACC, symbolId=info["id"],
            orderType=ProtoOAOrderType.Value("LIMIT"),
            tradeSide=ProtoOATradeSide.Value(s["side"]), volume=vol,
            limitPrice=entry, stopLoss=sl, takeProfit=tp,
            label="LBL", comment=s["code"], clientOrderId=f"LBL-{sig_id}")
    except (ValueError, KeyError, ArithmeticError) as e:
        update_order(sig_id, "rejected", f"Local validation: {e}")
        return
    if widened:
        order_notes[sig_id] = widened
        with db.conn() as c:
            c.execute("update signals set sl=%s, tp=%s where id=%s", (sl, tp, sig_id))
    request_id = f"LBL-{sig_id}"
    pending_orders[request_id] = sig_id
    update_order(sig_id, "submitting", "Awaiting broker confirmation")
    log.info("submitting signal=%s %s volume_cents=%s limit=%s sl=%s tp=%s", sig_id, sym, vol, entry, sl, tp)
    def failed(f):
        pending_orders.pop(request_id, None)
        update_order(sig_id, "unknown", f"No broker confirmation: {f.getErrorMessage()}; not automatically retried")
        return None
    try:
        # Use the raw Deferred: the generic request logger must not swallow submission failures.
        d = client.send(req, clientMsgId=request_id, responseTimeoutInSeconds=15)
        d.addCallback(lambda m: handle_order_message(m, sig_id))
        d.addErrback(failed)
    except Exception as e:
        pending_orders.pop(request_id, None)
        update_order(sig_id, "unknown", f"Submission interrupted: {e}; check cTrader before retrying")

def reconcile():
    """Pull open positions (entry, swap, commission) from cTrader."""
    if not ready:
        return
    def got(m):
        global reconciled
        try:
            res = check(m)
        except RuntimeError as e:
            log.warning("reconcile failed: %s", e); return
        reconciled = True
        open_positions.clear()
        open_positions.update(position_rows(res.position, all_names, symbols))
        sync_open_positions()
    send(ProtoOAReconcileReq(ctidTraderAccountId=ACC)).addCallbacks(got, lambda f: None)

def sync_open_positions():
    """Link open LBL broker positions back to scanner signals and attach a fallback SL only when a position has none."""
    now = time.time()
    live_ids = set(open_positions.keys())
    for pid in [k for k in sl_amend_sent if k not in live_ids]:
        del sl_amend_sent[pid]
    for pid, p in list(open_positions.items()):
        if p.get("sl") is not None:
            sl_amend_sent.pop(pid, None)
        if p.get("label") != "LBL":
            continue
        sig_id, intended_sl = None, None
        try:
            with db.conn() as c:
                row = c.execute("select id, status, sl from signals where position_id=%s", (pid,)).fetchone()
                if row:
                    sig_id, status, intended_sl = row
                    if status == "accepted":
                        c.execute("""update signals set status='filled',
                            fill_price=coalesce(fill_price, %s), filled_at=coalesce(filled_at, %s) where id=%s""",
                            (p["entry"], p["opened_at"], sig_id))
                        log.info("synced open position %s to signal %s (filled)", pid, sig_id)
                else:
                    candidates = c.execute("""select id, status, limit_price, sl, tp from signals
                        where position_id is null and status in ('accepted','filled','partially_filled')
                        and symbol=%s and side=%s and code=%s and created_at > now() - interval '30 days'
                        order by created_at desc limit 10""", (p["symbol"], p["side"], p["comment"] or "")).fetchall()
                    if candidates:
                        def rank(r):
                            _, _, lim, _, tp = r
                            tp_diff = abs(tp - p["tp"]) if (tp is not None and p["tp"] is not None) else 1e9
                            lim_diff = abs(lim - p["entry"]) if (lim is not None and p["entry"] is not None) else 1e9
                            return (tp_diff, lim_diff)
                        best = min(candidates, key=rank)
                        sig_id, status, _, intended_sl, _ = best
                        c.execute("""update signals set position_id=%s,
                            fill_price=coalesce(fill_price, %s), filled_at=coalesce(filled_at, %s),
                            status=case when status='accepted' then 'filled' else status end where id=%s""",
                            (pid, p["entry"], p["opened_at"], sig_id))
                        log.info("linked open position %s (%s %s) to signal %s", pid, p["symbol"], p["side"], sig_id)
        except Exception as e:
            log.warning("position sync failed for %s: %s", pid, e)
            continue
        if p.get("sl") is None and now - sl_amend_sent.get(pid, 0) > 60:
            info = symbols.get(p["symbol"])
            new_sl, reason = position_fallback_sl(p["side"], p["entry"], intended_sl, info, quotes.get(p["symbol"]), now)
            if new_sl is None:
                continue
            sl_amend_sent[pid] = now
            kwargs = {"ctidTraderAccountId": ACC, "positionId": int(pid), "stopLoss": new_sl}
            if p.get("tp") is not None:
                kwargs["takeProfit"] = p["tp"]
            req = ProtoOAAmendPositionSLTPReq(**kwargs)
            log.warning("ALERT position %s (%s) has no SL in cTrader; applying SL=%s (%s)", pid, p["symbol"], new_sl, reason)
            if sig_id is not None:
                try:
                    with db.conn() as c:
                        c.execute("update signals set note=case when note='' or note is null then %s else note || ' · ' || %s end where id=%s",
                                  (reason, reason, sig_id))
                except Exception as e:
                    log.warning("failed to save missing-SL note for signal %s: %s", sig_id, e)
            try:
                send(req)
            except Exception as e:
                log.warning("failed to send missing-SL amend for position %s: %s", pid, e)

def publish_positions():
    """Write open positions with PnL marked to the latest tick (bid for BUY, ask for SELL)."""
    if not ready:
        return
    rows = []
    for p in open_positions.values():
        px, pnl = floating_pnl(p["side"], p["entry"], p["volume_cents"], quotes.get(p["symbol"]))
        rows.append((p["position_id"], p["symbol"], p["side"], p["lots"], p["entry"], p["sl"], p["tp"], px, pnl,
                     p["swap"], p["commission"], p["label"], p["comment"], p["opened_at"]))
    try:
        with db.conn() as c:
            with c.transaction():
                c.execute("delete from positions")
                for row in rows:
                    c.execute("""insert into positions (position_id,symbol,side,lots,entry,sl,tp,current_price,pnl,
                        swap,commission,label,comment,opened_at,updated_at) values
                        (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())""", row)
    except Exception as e:
        log.warning("positions write failed: %s", e)

if __name__ == "__main__":
    db.init()
    with db.conn() as c:
        c.execute("""update signals set status='unknown', note='Previous submission has no saved broker confirmation; check cTrader history'
                     where status in ('pending','submitting','sent') and order_id is null""")
    beat(False, "starting")
    log.info("env=%s account=%s auto_execute=%s", ENV, ACC, AUTO)
    client.setConnectedCallback(on_connected)
    client.setDisconnectedCallback(on_disconnected)
    client.setMessageReceivedCallback(on_message)
    client.startService()
    task.LoopingCall(drain).start(0.2)
    task.LoopingCall(flush_bars).start(0.5)
    task.LoopingCall(watch_config).start(3.0)
    task.LoopingCall(reconcile).start(5.0)
    task.LoopingCall(publish_positions).start(1.0)
    task.LoopingCall(check_ttl).start(2.0)
    task.LoopingCall(backfill_closes).start(120.0, now=False)
    task.LoopingCall(prune_history).start(3600.0)
    task.LoopingCall(lambda: ready and beat(True, f"{len(symbols)} symbols, auto_execute={AUTO}")).start(30.0)
    reactor.run()
