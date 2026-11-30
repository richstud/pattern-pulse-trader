"""Open-position snapshots and live floating PnL (pure helpers, no network I/O)."""
from datetime import datetime, timezone


def floating_pnl(side, entry, volume_cents, quote):
    """Gross PnL in the symbol's quote currency at the price the position would close at.
    BUY closes at the bid, SELL at the ask. None when no live quote is available."""
    if not quote or entry is None:
        return None, None
    exit_px = quote.get("bid") if side == "BUY" else quote.get("ask")
    if exit_px is None:
        return None, None
    units = volume_cents / 100
    pnl = (exit_px - entry) * units if side == "BUY" else (entry - exit_px) * units
    return exit_px, pnl


def position_rows(positions, names, infos):
    """Map ProtoOAPosition messages to plain dicts. names: symbolId->name; infos: name->symbol info."""
    out = {}
    for p in positions:
        td = p.tradeData
        name = names.get(td.symbolId, str(td.symbolId))
        info = infos.get(name) or {}
        scale = 10 ** (p.moneyDigits if p.HasField("moneyDigits") else 2)
        lot = info.get("lotSize")
        out[str(p.positionId)] = {
            "position_id": str(p.positionId), "symbol": name,
            "side": "BUY" if td.tradeSide == 1 else "SELL",
            "volume_cents": td.volume, "lots": td.volume / lot if lot else None,
            "entry": p.price if p.HasField("price") else None,
            "sl": p.stopLoss if p.HasField("stopLoss") else None,
            "tp": p.takeProfit if p.HasField("takeProfit") else None,
            "swap": p.swap / scale, "commission": p.commission / scale,
            "label": td.label, "comment": td.comment,
            "opened_at": datetime.fromtimestamp(td.openTimestamp / 1000, timezone.utc) if td.openTimestamp else None,
        }
    return out


def month_start(ts_ms):
    d = datetime.fromtimestamp(ts_ms / 1000, timezone.utc)
    return int(datetime(d.year, d.month, 1, tzinfo=timezone.utc).timestamp() * 1000)


def next_month(ts_ms):
    d = datetime.fromtimestamp(ts_ms / 1000, timezone.utc)
    y, m = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
    return int(datetime(y, m, 1, tzinfo=timezone.utc).timestamp() * 1000)


def bar_start(tf, secs, ts_ms):
    return month_start(ts_ms) if tf == "MN1" else ts_ms // (secs * 1000) * secs * 1000


def bar_end(tf, secs, start_ms):
    return next_month(start_ms) if tf == "MN1" else start_ms + secs * 1000
