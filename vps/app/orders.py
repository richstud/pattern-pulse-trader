"""Broker-unit sizing, price validation and acknowledgement decoding (no network I/O)."""
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP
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
    # Broker stop distances are points (10^-digits) or percentages of price.
    def distance(field, reference):
        value = Decimal(str(info.get(field, 0)))
        mode = info.get("distanceSetIn", 1)
        if mode not in (1, 2):
            raise ValueError("INVALID_STOPS: unknown broker distance unit")
        return value * unit if mode == 1 else reference * value / 100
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