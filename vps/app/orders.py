"""Broker-unit sizing, price validation and acknowledgement decoding (no network I/O)."""
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAErrorRes, ProtoOAOrderErrorEvent, ProtoOAExecutionEvent)
from ctrader_open_api.messages.OpenApiModelMessages_pb2 import ProtoOAExecutionType


def order_volume(lots, info):
    # lotSize, minVolume, maxVolume and stepVolume are all already in cents.
    requested = Decimal(str(lots)) * Decimal(str(info["lotSize"]))
    minimum, maximum, step = (int(info[k]) for k in ("minVolume", "maxVolume", "stepVolume"))
    if not requested.is_finite() or requested <= 0 or minimum <= 0 or maximum < minimum or step <= 0:
        raise ValueError("INVALID_VOLUME: missing broker limits or non-positive configured lots")
    if requested > maximum:
        raise ValueError(f"INVALID_VOLUME: configured {lots} lots exceeds broker maximum")
    volume = int((requested / step).to_integral_value(rounding=ROUND_FLOOR)) * step
    if volume < minimum:
        min_lots = Decimal(minimum) / Decimal(str(info["lotSize"]))
        raise ValueError(f"INVALID_VOLUME: configured {lots} lots is below broker minimum {min_lots} lots after step rounding; size was not increased")
    return volume


def min_distance(info, field, reference):
    """Broker minimum stop distance in price: points (10^-digits) or a percentage of the reference price."""
    value = Decimal(str(info.get(field, 0)))
    mode = info.get("distanceSetIn", 1)
    if mode not in (1, 2):
        raise ValueError("INVALID_STOPS: unknown broker distance unit")
    return value * Decimal(1).scaleb(-int(info["digits"])) if mode == 1 else Decimal(str(reference)) * value / 100


def fallback_min_stop(signal, info, default_rr=2.0):
    """Only when no stop loss is set: apply cTrader's minimum stop-loss distance so no order goes out unprotected.
    Leaves any provided stop loss untouched. Returns (signal, note or None)."""
    raw_sl = signal.get("sl")
    if raw_sl is not None and raw_sl != "":
        try:
            if Decimal(str(raw_sl)).is_finite() and Decimal(str(raw_sl)) > 0:
                return signal, None
        except Exception:
            pass
    if signal.get("side") not in ("BUY", "SELL"):
        return signal, None
    raw_limit = signal.get("limit")
    if raw_limit is None or raw_limit == "":
        return signal, None
    unit = Decimal(1).scaleb(-int(info["digits"]))
    entry = Decimal(str(raw_limit)).quantize(unit, rounding=ROUND_HALF_UP)
    if not entry.is_finite() or entry <= 0:
        return signal, None
    need = max(min_distance(info, "slDistance", entry).quantize(unit, rounding=ROUND_CEILING), unit)
    buy = signal["side"] == "BUY"
    new_sl = entry - need if buy else entry + need
    if new_sl <= 0:
        return signal, None
    raw_tp = signal.get("tp")
    new_tp = None
    if raw_tp is not None and raw_tp != "":
        try:
            tp_dec = Decimal(str(raw_tp)).quantize(unit, rounding=ROUND_HALF_UP)
            if tp_dec.is_finite() and ((buy and tp_dec > entry) or (not buy and tp_dec < entry)):
                new_tp = tp_dec
        except Exception:
            pass
    if new_tp is None:
        rr = Decimal(str(default_rr if default_rr and default_rr > 0 else 2.0))
        new_tp = (entry + rr * need if buy else entry - rr * need).quantize(unit, rounding=ROUND_HALF_UP)
    note = f"No stop loss set; applied broker minimum stop loss {new_sl} (distance {need})"
    return dict(signal, sl=float(new_sl), tp=float(new_tp)), note


def position_fallback_sl(side, entry, intended_sl, info, quote=None, now=None):
    """For an open bot position that arrived in cTrader with no stop loss: use its saved intended SL when still valid
    for the current market, otherwise apply cTrader's minimum stop-loss distance. Returns (sl_price, note) or (None, None)."""
    if side not in ("BUY", "SELL") or entry is None or not info:
        return None, None
    unit = Decimal(1).scaleb(-int(info["digits"]))
    entry_d = Decimal(str(entry)).quantize(unit, rounding=ROUND_HALF_UP)
    if not entry_d.is_finite() or entry_d <= 0:
        return None, None
    buy = side == "BUY"
    market = None
    if quote and now is not None and 0 <= now - quote.get("time", -1e18) <= 30:
        px = quote.get("bid") if buy else quote.get("ask")
        if px is not None and px > 0:
            market = Decimal(str(px)).quantize(unit, rounding=ROUND_HALF_UP)
    if intended_sl is not None and intended_sl > 0:
        sl_d = Decimal(str(intended_sl)).quantize(unit, rounding=ROUND_HALF_UP)
        ref_ok = (sl_d < entry_d if buy else sl_d > entry_d) and abs(entry_d - sl_d) >= min_distance(info, "slDistance", entry_d)
        mkt_ok = market is None or ((sl_d < market if buy else sl_d > market) and abs(market - sl_d) >= min_distance(info, "slDistance", market))
        if ref_ok and mkt_ok:
            return float(sl_d), f"Missing SL on open position; restored intended stop loss {sl_d}"
    anchor = (min(entry_d, market) if buy else max(entry_d, market)) if market is not None else entry_d
    need = max(min_distance(info, "slDistance", anchor).quantize(unit, rounding=ROUND_CEILING), unit)
    new_sl = anchor - need if buy else anchor + need
    if new_sl <= 0:
        return None, None
    return float(new_sl), f"Missing SL on open position; applied broker minimum stop loss {new_sl}"


def widen_stop(signal, info):
    """Only when the user enabled it: a stop closer than the broker minimum is moved out to exactly that minimum and
    the target keeps the same multiple of the new risk. The entry is never moved. Returns (signal, note or None)."""
    unit = Decimal(1).scaleb(-int(info["digits"]))
    raw = [Decimal(str(signal[k])) for k in ("limit", "sl", "tp")]
    if signal.get("side") not in ("BUY", "SELL") or not all(p.is_finite() and p > 0 for p in raw) or raw[0] == raw[1]:
        return signal, None
    entry, sl = (p.quantize(unit, rounding=ROUND_HALF_UP) for p in raw[:2])
    need = min_distance(info, "slDistance", entry).quantize(unit, rounding=ROUND_CEILING)
    if abs(entry - sl) >= need:
        return signal, None
    rr = abs(raw[2] - raw[0]) / abs(raw[0] - raw[1])
    buy = signal["side"] == "BUY"
    new_sl = entry - need if buy else entry + need
    new_tp = (entry + rr * need if buy else entry - rr * need).quantize(unit, rounding=ROUND_HALF_UP)
    note = f"Stop widened from {sl} to {new_sl} (broker minimum distance {need}); target kept at {float(rr):.2f}R"
    return dict(signal, sl=float(new_sl), tp=float(new_tp)), note


def expiry_reason(side, risk, age_secs, tf_secs, closest, quote, now, candles=None, runaway_r=None):
    """Why a still-unfilled limit order should be cancelled, or None. closest = the price nearest to the entry seen
    since the order was tracked (lowest ask for BUY, highest bid for SELL)."""
    if candles and tf_secs and age_secs >= candles * tf_secs:
        return f"Expired: not filled within {candles} candles"
    if runaway_r and risk > 0 and closest is not None and quote and 0 <= now - quote.get("time", -1e18) <= 30:
        ran = quote["ask"] - closest if side == "BUY" else closest - quote["bid"]
        if ran >= runaway_r * risk:
            return f"Expired: price ran {runaway_r:g}R away from its closest approach without filling"
    return None


def fill_details(event):
    """Position, price and time of an entry fill from a broker execution event (deal, order, or position fields)."""
    d = event.deal if event.HasField("deal") else None
    o = event.order if event.HasField("order") else None
    p = event.position if event.HasField("position") else None
    pid = (d.positionId if d and d.positionId else 0) or (p.positionId if p and p.positionId else 0) or (o.positionId if o and o.positionId else 0)
    price = (d.executionPrice if d and d.HasField("executionPrice") else
             o.executionPrice if o and o.HasField("executionPrice") else
             p.price if p and p.HasField("price") else None)
    ts = ((d.executionTimestamp if d and d.executionTimestamp else 0) or
          (p.tradeData.openTimestamp if p and p.tradeData.openTimestamp else 0) or
          (o.utcLastUpdateTimestamp if o and o.utcLastUpdateTimestamp else 0) or
          (p.utcLastUpdateTimestamp if p and p.utcLastUpdateTimestamp else 0) or None)
    if not pid and price is None and ts is None:
        return None
    return {"position_id": str(pid) if pid else None, "price": price, "ts": ts}


def close_details(deal):
    """Exit price, time and realised PnL (account currency, incl. swap and commission) of a closing deal; else None."""
    if not deal.HasField("closePositionDetail") or not deal.positionId:
        return None
    c = deal.closePositionDetail
    scale = 10 ** (c.moneyDigits if c.HasField("moneyDigits") else deal.moneyDigits if deal.HasField("moneyDigits") else 2)
    return {"position_id": str(deal.positionId), "deal_id": str(deal.dealId),
            "price": deal.executionPrice if deal.HasField("executionPrice") else None,
            "ts": deal.executionTimestamp or None, "pnl": (c.grossProfit + c.swap + c.commission) / scale}


def exit_reason(side, price, sl, tp, protective=False):
    """TP hit / SL hit from where the position closed; protective = closed by its own stop-loss/take-profit order."""
    if price is None or sl is None or tp is None:
        return "Closed"
    buy, tol = side == "BUY", abs(tp - sl) * 0.02
    if (price >= tp - tol) if buy else (price <= tp + tol):
        return "TP hit"
    if (price <= sl + tol) if buy else (price >= sl - tol):
        return "SL hit"
    if protective:
        return "TP hit" if abs(price - tp) < abs(price - sl) else "SL hit"
    return "Closed manually"


def order_prices(signal, info, quote, now):
    digits = int(info["digits"])
    unit = Decimal(1).scaleb(-digits)
    def rounded(value):
        price = Decimal(str(value))
        if not price.is_finite() or price <= 0:
            raise ValueError("INVALID_STOPS: prices must be finite and positive")
        return price.quantize(unit, rounding=ROUND_HALF_UP)
    entry, sl, tp = (rounded(signal[k]) for k in ("limit", "sl", "tp"))
    buy = signal["side"] == "BUY"
    if signal["side"] not in ("BUY", "SELL") or not (sl < entry < tp if buy else tp < entry < sl):
        raise ValueError("INVALID_STOPS: base zone or target collapses at broker precision, or levels have the wrong direction")
    if not quote or now - quote["time"] > 30 or now < quote["time"]:
        raise ValueError("STALE_QUOTE: no recent bid/ask; order not submitted")
    bid, ask = (Decimal(str(quote[k])) for k in ("bid", "ask"))
    if not bid.is_finite() or not ask.is_finite() or bid <= 0 or ask < bid:
        raise ValueError("INVALID_QUOTE: a valid bid/ask is required")
    if (buy and entry >= ask) or (not buy and entry <= bid):
        raise ValueError("INVALID_LIMIT: boring-zone entry is on the wrong side of the current market; entry was not moved")
    def distance(field, reference):
        return min_distance(info, field, reference)
    market = bid if buy else ask
    for field, level in (("slDistance", sl), ("tpDistance", tp)):
        if abs(entry - level) < distance(field, entry) or abs(market - level) < distance(field, market):
            raise ValueError(f"INVALID_STOPS: {field} below broker minimum; boring-zone levels were not widened")
    return tuple(float(p) for p in (entry, sl, tp))


def order_outcome(message):
    """None is NOT success: only explicit broker execution events confirm an order."""
    if isinstance(message, (ProtoOAErrorRes, ProtoOAOrderErrorEvent)):
        return "rejected", f"{message.errorCode}: {message.description}", str(message.orderId) if isinstance(message, ProtoOAOrderErrorEvent) and message.HasField("orderId") else None
    if not isinstance(message, ProtoOAExecutionEvent):
        return None
    event = ProtoOAExecutionType.Name(message.executionType)
    states = {"ORDER_ACCEPTED": "accepted", "ORDER_FILLED": "filled", "ORDER_PARTIAL_FILL": "partially_filled",
              "ORDER_REJECTED": "rejected", "ORDER_CANCELLED": "cancelled", "ORDER_EXPIRED": "expired"}
    status = states.get(event)
    if not status:
        return None
    order_id = str(message.order.orderId) if message.HasField("order") else None
    if status in ("accepted", "filled", "partially_filled") and (not order_id or message.order.orderId <= 0):
        return None
    note = message.errorCode if message.HasField("errorCode") and message.errorCode else event
    return status, note, order_id