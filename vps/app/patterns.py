"""Legin-Boring-Legout detector. MUST mirror src/lib/patterns.ts."""
from math import isfinite, nan

def tr(c, p):
    if p is None:
        return c["h"] - c["l"]
    return max(c["h"] - c["l"], abs(c["h"] - p["c"]), abs(c["l"] - p["c"]))

def atr_series(cs, n=14, up_to=None):
    """TradingView ta.atr(n): Wilder RMA of TR seeded with the SMA of the first n TRs; includes the current bar."""
    up_to = len(cs) - 1 if up_to is None else min(up_to, len(cs) - 1)
    out, s, a = [], 0.0, nan
    for k in range(up_to + 1):
        t = tr(cs[k], cs[k - 1] if k else None)
        if k < n - 1:
            s += t; out.append(nan); continue
        a = (s + t) / n if k == n - 1 else (a * (n - 1) + t) / n
        out.append(a)
    return out

def atr(cs, i, n=14):
    return atr_series(cs, n, i)[i]

def body(c):
    rng = c["h"] - c["l"]
    return abs(c["c"] - c["o"]) / rng if rng > 0 else 0

def size(c):
    return c["h"] - c["l"]  # wick to wick

MAX_BORING = 3
MAX_LEGOUT = 3
BORING_MAX_BODY = 0.5
FRESH_LOOKBACK = 20  # candles before the legin checked by the fresh zone filter
FIAT = {"USD", "EUR", "GBP", "JPY", "CHF", "AUD", "CAD", "NZD", "SGD", "HKD", "MXN", "ZAR", "TRY", "NOK", "SEK", "DKK",
        "PLN", "CNH", "HUF", "CZK"}

def buffer_unit(symbol):
    """(unit, size in price) a per-ticker buffer is typed in: forex = pips, metals/crypto = quote currency, rest = points."""
    s = "".join(ch for ch in symbol.upper() if ch.isascii() and ch.isalnum())
    if len(s) == 6 and s[:3] in FIAT and s[3:] in FIAT:
        return "pips", 0.01 if s[3:] in ("JPY", "HUF") else 0.0001
    if len(s) >= 6 and s.isalpha() and s[-3:] in FIAT:
        return s[-3:], 1
    return "points", 1

def symbol_pads(cfg, sym):
    """Per-ticker (entry, stop) buffers converted from their natural unit to price."""
    b = (cfg.get("symbol_buffers") or {}).get(sym) if sym and cfg.get("symbol_buffers_enabled", True) else None
    size = buffer_unit(sym)[1] if sym else 1
    return max(0.0, float((b or {}).get("entry", 0) or 0)) * size, max(0.0, float((b or {}).get("sl", 0) or 0)) * size
VOLUME_LABEL = {"gt": "> legin", "gte": "≥ legin", "lt": "< legin", "any": "any"}

def volume_ok(mode, out, legin):
    return {"any": True, "gt": out > legin, "gte": out >= legin, "lt": out < legin}.get(mode, out > legin)

def tp_multiple(cfg, tf_secs):
    base = cfg.get("reward_risk", 2.0)
    if tf_secs is None:
        return base
    return cfg.get("tp_rr_fast", base) if tf_secs < 300 else cfg.get("tp_rr_slow", base)

def order_levels(up, zh, zl, rr, cfg, spread=0.0, sym=None):
    """Entry = zone border moved toward the market by optional spread and per-ticker buffer; stop = opposite border
    padded by optional spread, % buffer and per-ticker buffer; TP = rr x risk (risk includes every padding)."""
    spread = max(0.0, spread)
    entry_buf, sl_buf = symbol_pads(cfg, sym)
    entry_pad = (spread if cfg.get("entry_add_spread") else 0.0) + entry_buf
    limit, border = (zh + entry_pad, zl) if up else (zl - entry_pad, zh)
    pad = (spread if cfg.get("sl_add_spread") else 0.0) + sl_buf + \
          (abs(border) * max(0.0, cfg.get("sl_buffer_pct", 0.0)) / 100 if cfg.get("sl_buffer_enabled") else 0.0)
    sl = border - pad if up else border + pad
    risk = abs(limit - sl)
    tp = limit + risk * rr if up else limit - risk * rr
    return limit, sl, tp

def evaluate(cs, i, cfg, spread=0.0, tf_secs=None, sym=None):
    """i = legin index. None = no candidate; {"ok": True, ...signal} or {"ok": False, "reason": ...}."""
    if i < 1 or i >= len(cs):
        return None
    n, mb = cfg["atr_period"], cfg["min_body_ratio"]
    lsm = cfg.get("legin_size_multiple", cfg.get("size_multiple", 2.0))
    osm = cfg.get("legout_size_multiple", cfg.get("size_multiple", 2.0))
    vmode = cfg.get("legout_volume", "gt")
    atrs = atr_series(cs, n, i + MAX_BORING + MAX_LEGOUT + 1)
    li = cs[i]
    li_tr, li_atr = tr(li, cs[i - 1]), atrs[i]
    if not (li_tr > li_atr and body(li) >= mb):
        return None
    s_in = size(li)
    nb = 0
    while i + nb + 1 < len(cs) and body(cs[i + nb + 1]) < BORING_MAX_BODY:
        nb += 1
    if nb == 0 or i + nb + 1 >= len(cs):
        return None

    def fail(reason, end, lo=0):
        return {"ok": False, "reason": reason, "boring_count": min(nb, MAX_BORING), "legout_count": lo,
                "legin_ts": li["t"], "end_ts": cs[end]["t"], "end_index": end, "tr_legin": li_tr, "atr_legin": li_atr}

    if nb > MAX_BORING:
        return fail(f"{nb} boring candles (max {MAX_BORING})", i + MAX_BORING + 1)
    zh, zl = float("-inf"), float("inf")
    for k in range(1, nb + 1):
        bi = i + k
        b = cs[bi]
        b_tr, b_atr = tr(b, cs[bi - 1]), atrs[bi]
        if not (b_tr < b_atr):
            return fail(f"Boring #{k} TR {b_tr:.5f} ≥ ATR {b_atr:.5f}", bi)
        if not (li["v"] > b["v"]):
            return fail(f"Boring #{k} volume not below legin volume", bi)
        if s_in < lsm * size(b):
            return fail(f"Legin size not {lsm:g}× boring #{k} size", bi)
        zh, zl = max(zh, b["h"]), min(zl, b["l"])
    start = i + nb + 1
    if not isfinite(zh) or not isfinite(zl) or zh <= zl:
        return fail("Boring zone has zero or invalid wick-to-wick size", start)
    in_up, pre = li["c"] > li["o"], cs[i - 1]
    if not (pre["c"] > pre["o"] if in_up else pre["c"] < pre["o"]):
        return fail("Pre-legin candle does not match legin direction", start)
    if cfg.get("fresh_zone_filter", True):
        for k in range(max(0, i - FRESH_LOOKBACK), i):
            if cs[k]["h"] >= zl and cs[k]["l"] <= zh:
                return fail(f"Fresh zone filter: price already traded in this zone {i - k} candle(s) before the legin", start)
    legout_rule = cfg.get("legout_rule", True)
    up = cs[start]["c"] > cs[start]["o"]
    total = 0.0
    for k in range(1, MAX_LEGOUT + 1):
        j = start + k - 1
        if j >= len(cs):
            return None
        o = cs[j]
        if k > 1:
            p = cs[j - 1]
            if (o["c"] > o["o"]) != up:
                return fail(f"Legout size {total:.5f} < {osm:g}× legin {s_in:.5f} (legout #{k} not a continuation)", j, k - 1)
            if legout_rule and ((o["o"] < p["c"]) if up else (o["o"] > p["c"])):
                return fail(f"Legout #{k} opened {'below' if up else 'above'} legout #{k - 1} close", j, k)
            if legout_rule and ((o["l"] <= zh) if up else (o["h"] >= zl)):
                return fail(f"Legout #{k} wick touched boring {'high' if up else 'low'}", j, k)
        if (o["l"] <= zl) if up else (o["h"] >= zh):
            return fail(f"Legout #{k} breached base zone boundary", j, k)
        o_tr, o_atr = tr(o, cs[j - 1]), atrs[j]
        if not (o_tr > o_atr):
            return fail(f"Legout #{k} TR {o_tr:.5f} < ATR {o_atr:.5f}", j, k)
        if body(o) < mb:
            return fail(f"Legout #{k} body {body(o) * 100:.1f}% < 60.0%", j, k)
        if not volume_ok(vmode, o["v"], li["v"]):
            return fail(f"Legout #{k} volume not {VOLUME_LABEL.get(vmode, '> legin')} volume", j, k)
        total += size(o)
        if total >= osm * s_in:
            code = ("RBR" if in_up else "DBR") if up else ("RBD" if in_up else "DBD")
            limit, sl, tp = order_levels(up, zh, zl, tp_multiple(cfg, tf_secs), cfg, spread, sym)
            return {"ok": True, "code": code, "side": "BUY" if up else "SELL", "limit": limit,
                    "sl": sl, "tp": tp, "boring_high": zh, "boring_low": zl, "boring_count": nb,
                    "base_ts": cs[i + nb]["t"], "legout_offset": k, "end_index": j}
    return fail(f"Legout size {total:.5f} < {osm:g}× legin {s_in:.5f} after {MAX_LEGOUT} candles", start + MAX_LEGOUT - 1, MAX_LEGOUT)

def detect(cs, i, cfg, spread=0.0, tf_secs=None, sym=None):
    r = evaluate(cs, i, cfg, spread, tf_secs, sym)
    return r if r and r["ok"] else None
