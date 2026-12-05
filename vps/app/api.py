"""REST API for the dashboard. Reached through the Netlify proxy at /api/*."""
import os, re, yaml
from fastapi import FastAPI, Header, HTTPException, Depends, Body
from fastapi.middleware.cors import CORSMiddleware
from . import db

app = FastAPI(title="LBL Scanner API")
app.add_middleware(CORSMiddleware, allow_origins=[os.environ.get("CORS_ORIGIN", "*")],
                   allow_methods=["GET", "PUT"], allow_headers=["X-API-Key", "Content-Type"])

def auth(x_api_key: str = Header(default="")):
    if not os.environ.get("API_KEY") or x_api_key != os.environ["API_KEY"]:
        raise HTTPException(401, "invalid api key")

@app.on_event("startup")
def startup():
    db.init()

@app.get("/health")
def health():
    return {"ok": True}

@app.get("/status", dependencies=[Depends(auth)])
def status():
    with db.conn() as c:
        r = c.execute("select updated_at, connected, env, account_id, detail from heartbeat where id=1").fetchone()
    if not r:
        return {"connected": False, "detail": "engine not started"}
    return {"updated_at": r[0].isoformat(), "connected": r[1], "env": r[2], "account_id": r[3], "detail": r[4]}

@app.get("/signals", dependencies=[Depends(auth)])
def signals(limit: int = 100):
    with db.conn() as c:
        cur = c.execute("""select id, created_at, symbol, timeframe, code, side, boring_high, boring_low,
            limit_price, sl, tp, status, note from signals order by id desc limit %s""", (min(limit, 500),))
        cols = [d.name for d in cur.description]
        return [dict(zip(cols, row)) | {"created_at": row[1].isoformat()} for row in cur.fetchall()]

@app.get("/rejections", dependencies=[Depends(auth)])
def rejections(limit: int = 100):
    with db.conn() as c:
        cur = c.execute("""select id, created_at, symbol, timeframe, legin_ts, end_ts, boring_count, legout_count,
            tr_legin, atr_legin, reason from rejections order by id desc limit %s""", (min(limit, 500),))
        cols = [d.name for d in cur.description]
        return [dict(zip(cols, row)) | {"created_at": row[1].isoformat()} for row in cur.fetchall()]

@app.get("/positions", dependencies=[Depends(auth)])
def positions():
    """Open broker positions with floating PnL marked to the latest tick (quote currency)."""
    with db.conn() as c:
        cur = c.execute("""select position_id, symbol, side, lots, entry, sl, tp, current_price, pnl, swap,
            commission, label, comment, opened_at, updated_at from positions order by opened_at desc nulls last""")
        cols = [d.name for d in cur.description]
        return [dict(zip(cols, row)) | {"opened_at": row[13].isoformat() if row[13] else None,
                "updated_at": row[14].isoformat() if row[14] else None} for row in cur.fetchall()]

@app.get("/config", dependencies=[Depends(auth)])
def config():
    return yaml.safe_load(open("config.yaml"))

ALLOWED_TF = {"S1","S5","S10","S15","S30","S45","M1","M2","M3","M4","M5","M10","M15","M30","M45","M75","M125",
              "H1","H2","H4","H12","D1","W1","MN1"}
SYMBOL_RE = re.compile(r"^[A-Za-z0-9._#-]{1,20}$")

@app.put("/config/watchlist", dependencies=[Depends(auth)])
def save_watchlist(watchlist: dict = Body(..., embed=True)):
    """Replace the watchlist (max 6 symbols x 13 timeframes). The engine restarts itself to apply it."""
    if not isinstance(watchlist, dict) or not 1 <= len(watchlist) <= 6:
        raise HTTPException(400, "choose 1 to 6 symbols")
    clean = {}
    for sym, tfs in watchlist.items():
        if not isinstance(sym, str) or not SYMBOL_RE.match(sym):
            raise HTTPException(400, f"invalid symbol {sym!r}")
        if not isinstance(tfs, list) or not 1 <= len(tfs) <= 13 or any(t not in ALLOWED_TF for t in tfs):
            raise HTTPException(400, f"{sym}: choose 1 to 13 supported timeframes")
        clean[sym] = list(dict.fromkeys(tfs))
    cfg = yaml.safe_load(open("config.yaml"))
    cfg["watchlist"] = clean
    with open("config.yaml", "w") as f:  # write in place: keeps the shared bind-mounted file
        yaml.safe_dump(cfg, f, sort_keys=False, default_flow_style=None)
    return {"ok": True, "watchlist": clean}


@app.put("/config/atr", dependencies=[Depends(auth)])
def save_atr(atr_period: int = Body(..., embed=True)):
    """Switch ATR period (14 or 100). The engine restarts itself to apply it."""
    if atr_period not in (14, 100):
        raise HTTPException(400, "ATR period must be 14 or 100")
    cfg = yaml.safe_load(open("config.yaml"))
    cfg["atr_period"] = atr_period
    with open("config.yaml", "w") as f:
        yaml.safe_dump(cfg, f, sort_keys=False, default_flow_style=None)
    return {"ok": True, "atr_period": atr_period}


@app.put("/config/volume", dependencies=[Depends(auth)])
def save_volume(volume_lots: float = Body(..., embed=True)):
    """Set the trade size in lots. The engine applies it to the next order without restarting."""
    if not 0.01 <= volume_lots <= 100:
        raise HTTPException(400, "trade size must be between 0.01 and 100 lots")
    cfg = yaml.safe_load(open("config.yaml"))
    cfg["volume_lots"] = round(volume_lots, 2)
    with open("config.yaml", "w") as f:
        yaml.safe_dump(cfg, f, sort_keys=False, default_flow_style=None)
    return {"ok": True, "volume_lots": cfg["volume_lots"]}


TRADING_KEYS = {"tp_rr_fast": (0.1, 20), "tp_rr_slow": (0.1, 20), "sl_buffer_pct": (0, 5),
                "legin_size_multiple": (1, 10), "legout_size_multiple": (1, 10)}

@app.put("/config/trading", dependencies=[Depends(auth)])
def save_trading(settings: dict = Body(..., embed=True)):
    """TP multiples (x risk), SL spread/buffer, size multiples and legout volume rule. Applied without a restart."""
    if not isinstance(settings, dict):
        raise HTTPException(400, "settings must be an object")
    clean = {}
    for k, (lo, hi) in TRADING_KEYS.items():
        if k in settings:
            v = settings[k]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                raise HTTPException(400, f"{k} must be between {lo} and {hi}")
            clean[k] = round(float(v), 4)
    for k in ("sl_add_spread", "sl_buffer_enabled"):
        if k in settings:
            if not isinstance(settings[k], bool):
                raise HTTPException(400, f"{k} must be true or false")
            clean[k] = settings[k]
    if "legout_volume" in settings:
        if settings["legout_volume"] not in ("gt", "gte", "lt", "any"):
            raise HTTPException(400, "legout_volume must be gt, gte, lt or any")
        clean["legout_volume"] = settings["legout_volume"]
    cfg = yaml.safe_load(open("config.yaml"))
    cfg.update(clean)
    with open("config.yaml", "w") as f:
        yaml.safe_dump(cfg, f, sort_keys=False, default_flow_style=None)
    return {"ok": True, **clean}
