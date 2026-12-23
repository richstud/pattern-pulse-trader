"""Run with: python -m unittest app.test_orders (from vps/). No broker connection required."""
import unittest
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAExecutionEvent, ProtoOAOrderErrorEvent, ProtoOAErrorRes, ProtoOAAccountAuthRes)
from ctrader_open_api.messages.OpenApiModelMessages_pb2 import ProtoOAExecutionType
from .orders import order_volume, order_prices, order_outcome
from .patterns import evaluate


INFO = {"digits": 2, "lotSize": 100, "minVolume": 1, "maxVolume": 10000,
        "stepVolume": 1, "slDistance": 0, "tpDistance": 0, "distanceSetIn": 1}
SIGNAL = {"side": "BUY", "limit": 43.62, "sl": 43.60, "tp": 43.66}
QUOTE = {"bid": 43.70, "ask": 43.72, "time": 100}


class OrderRulesTest(unittest.TestCase):
    def test_crypto_volume_preserves_cents_below_100(self):
        self.assertEqual(order_volume(0.1, INFO), 10)

    def test_forex_volume_uses_broker_lot_size_in_cents(self):
        self.assertEqual(order_volume(0.1, dict(INFO, lotSize=10000000, minVolume=1000,
                                            stepVolume=1000, maxVolume=100000000)), 1000000)

    def test_rounds_down_to_broker_step_without_increasing_lots(self):
        self.assertEqual(order_volume(0.129, dict(INFO, stepVolume=5)), 10)

    def test_rejects_below_minimum_instead_of_raising_size(self):
        with self.assertRaisesRegex(ValueError, "size was not increased"):
            order_volume(0.1, dict(INFO, minVolume=100))

    def test_rejects_above_broker_maximum(self):
        with self.assertRaisesRegex(ValueError, "maximum"):
            order_volume(101, INFO)

    def test_rejects_missing_volume_limits(self):
        with self.assertRaisesRegex(ValueError, "missing broker"):
            order_volume(0.1, dict(INFO, stepVolume=0))

    def test_keeps_boring_zone_order_levels_and_two_r_target(self):
        self.assertEqual(order_prices(SIGNAL, INFO, QUOTE, 100), (43.62, 43.60, 43.66))

    def test_rejects_equal_prices_after_broker_rounding(self):
        with self.assertRaisesRegex(ValueError, "collapses"):
            order_prices(dict(SIGNAL, limit=43.864, sl=43.861, tp=43.869), INFO, QUOTE, 100)

    def test_enforces_stop_distance_in_broker_points(self):
        with self.assertRaisesRegex(ValueError, "slDistance"):
            order_prices(SIGNAL, dict(INFO, slDistance=3), QUOTE, 100)

    def test_enforces_stop_distance_in_percent(self):
        with self.assertRaisesRegex(ValueError, "slDistance"):
            order_prices(SIGNAL, dict(INFO, slDistance=1, distanceSetIn=2), QUOTE, 100)

    def test_rejects_stale_bid_ask(self):
        with self.assertRaisesRegex(ValueError, "STALE_QUOTE"):
            order_prices(SIGNAL, INFO, QUOTE, 131)

    def test_does_not_turn_invalid_buy_limit_into_market_order(self):
        with self.assertRaisesRegex(ValueError, "INVALID_LIMIT"):
            order_prices(dict(SIGNAL, limit=43.73, sl=43.60, tp=43.99), INFO, QUOTE, 100)

    def test_valid_sell_limit(self):
        self.assertEqual(order_prices({"side": "SELL", "limit": 43.80, "sl": 43.90, "tp": 43.60},
                                      INFO, QUOTE, 100), (43.80, 43.90, 43.60))

    def test_broker_order_error_is_rejected_with_exact_reason(self):
        event = ProtoOAOrderErrorEvent(ctidTraderAccountId=1, errorCode="TRADING_BAD_VOLUME", description="Below minimum")
        self.assertEqual(order_outcome(event), ("rejected", "TRADING_BAD_VOLUME: Below minimum", None))

    def test_general_broker_error_is_rejected(self):
        self.assertEqual(order_outcome(ProtoOAErrorRes(errorCode="INVALID_STOPS", description="Too close")),
                         ("rejected", "INVALID_STOPS: Too close", None))

    def test_execution_rejection_is_not_sent(self):
        event = ProtoOAExecutionEvent(ctidTraderAccountId=1, executionType=ProtoOAExecutionType.Value("ORDER_REJECTED"), errorCode="INVALID_STOPS")
        self.assertEqual(order_outcome(event), ("rejected", "INVALID_STOPS", None))

    def test_acceptance_and_fill_require_real_order_id(self):
        for event_name, status in (("ORDER_ACCEPTED", "accepted"), ("ORDER_FILLED", "filled"), ("ORDER_PARTIAL_FILL", "partially_filled")):
            event = ProtoOAExecutionEvent(ctidTraderAccountId=1, executionType=ProtoOAExecutionType.Value(event_name))
            self.assertIsNone(order_outcome(event))
            event.order.orderId = 123
            self.assertEqual(order_outcome(event), (status, event_name, "123"))

    def test_unrelated_response_is_not_success(self):
        self.assertIsNone(order_outcome(ProtoOAAccountAuthRes(ctidTraderAccountId=1)))

    def test_python_detector_rejects_zero_base_zone(self):
        cs = [{"t": i, "o": 100, "h": 101, "l": 99, "c": 100.2, "v": 100} for i in range(20)]
        cs.extend([{"t": 20, "o": 100, "h": 104.2, "l": 99.8, "c": 104, "v": 200},
                   {"t": 21, "o": 104, "h": 104, "l": 104, "c": 104, "v": 120},
                   {"t": 22, "o": 104, "h": 113.2, "l": 103.8, "c": 113, "v": 400}])
        result = evaluate(cs, 20, {"atr_period": 14, "min_body_ratio": .6, "size_multiple": 2, "reward_risk": 2})
        self.assertIsNotNone(result)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "Boring zone has zero or invalid wick-to-wick size")


if __name__ == "__main__":
    unittest.main()

class DetectorRulesTest(unittest.TestCase):
    """Mirrors the TradingView ATR / pre-legin / zone breach / stop buffer tests in src/lib/patterns.test.ts."""
    CFG = {"atr_period": 14, "min_body_ratio": .6, "size_multiple": 2, "reward_risk": 2}

    def build(self, pre_green=True, legout_low=None):
        cs = [{"t": i, "o": 100, "h": 101, "l": 99, "c": 100.2, "v": 100} for i in range(20)]
        if not pre_green:
            cs[19] = dict(cs[19], c=99.8)
        cs += [{"t": 20, "o": 100, "h": 104.2, "l": 99.8, "c": 104, "v": 200},
               {"t": 21, "o": 104, "h": 105, "l": 103, "c": 104.2, "v": 120},
               {"t": 22, "o": 104, "h": 113.2, "l": 103.8 if legout_low is None else legout_low, "c": 113, "v": 400}]
        return cs

    def test_atr_matches_wilder_rma(self):
        from .patterns import atr
        cs = [{"t": i, "o": 100, "h": 100 + r / 2, "l": 100 - r / 2, "c": 100, "v": 1} for i, r in enumerate([2, 4, 6, 8])]
        self.assertAlmostEqual(atr(cs, 2, 3), 4)
        self.assertAlmostEqual(atr(cs, 3, 3), (4 * 2 + 8) / 3)

    def test_detects_and_rejects_pre_legin_colour(self):
        self.assertTrue(evaluate(self.build(), 20, self.CFG)["ok"])
        self.assertEqual(evaluate(self.build(pre_green=False), 20, self.CFG)["reason"], "Pre-legin candle does not match legin direction")

    def test_rejects_legout_touching_zone_low(self):
        self.assertEqual(evaluate(self.build(legout_low=103), 20, self.CFG)["reason"], "Legout #1 breached base zone boundary")

    def test_stop_on_zone_edge_when_padding_off(self):
        r = evaluate(self.build(), 20, self.CFG, spread=1.0)
        self.assertEqual((r["limit"], r["sl"], r["tp"]), (105, 103, 109))

    def test_buffer_percent_and_spread_widen_risk_and_tp(self):
        cfg = dict(self.CFG, sl_add_spread=True, sl_buffer_enabled=True, sl_buffer_pct=1.0, tp_rr_fast=3, tp_rr_slow=2)
        r = evaluate(self.build(), 20, cfg, spread=0.5, tf_secs=60)
        self.assertAlmostEqual(r["sl"], 103 - 0.5 - 1.03)
        self.assertAlmostEqual(r["tp"], 105 + 3 * (105 - r["sl"]))
        self.assertAlmostEqual(evaluate(self.build(), 20, cfg, 0.5, 300)["tp"], 105 + 2 * (105 - r["sl"]))


class LegoutAndZoneRulesTest(unittest.TestCase):
    """Client rules: legout #2/#3 open at or beyond the previous legout close and never touch the entry edge;
    fresh zone filter; spread and per-ticker buffers on the entry. Mirrors src/lib/patterns.test.ts."""
    CFG = {"atr_period": 14, "min_body_ratio": .6, "size_multiple": 2, "reward_risk": 2}
    OUT1 = {"t": 22, "o": 104, "h": 109, "l": 103.8, "c": 108.8, "v": 400}

    def head(self):
        cs = [{"t": i, "o": 100, "h": 101, "l": 99, "c": 100.2, "v": 100} for i in range(20)]
        return cs + [{"t": 20, "o": 100, "h": 104.2, "l": 99.8, "c": 104, "v": 200},
                     {"t": 21, "o": 104, "h": 105, "l": 103, "c": 104.2, "v": 120}]

    def two(self, **second):
        return self.head() + [self.OUT1, dict({"t": 23, "o": 108.8, "h": 113, "l": 108.7, "c": 112.9, "v": 400}, **second)]

    def test_second_legout_opening_at_previous_close_passes(self):
        self.assertTrue(evaluate(self.two(), 20, self.CFG)["ok"])

    def test_second_legout_opening_below_previous_close_fails(self):
        r = evaluate(self.two(o=108.7, l=108.6), 20, self.CFG)
        self.assertEqual(r["reason"], "Legout #2 opened below legout #1 close")

    def test_second_legout_wick_touching_boring_high_fails(self):
        r = evaluate(self.two(l=105, h=113.5, c=113.4), 20, self.CFG)
        self.assertEqual(r["reason"], "Legout #2 wick touched boring high")

    def test_legout_rule_can_be_switched_off(self):
        self.assertTrue(evaluate(self.two(o=108.7, l=108.6), 20, dict(self.CFG, legout_rule=False))["ok"])

    def test_fresh_zone_filter_rejects_a_zone_price_already_traded_in(self):
        cs = self.two()
        cs[10] = dict(cs[10], h=103.5)  # ten candles before the legin, inside the 103-105 zone
        r = evaluate(cs, 20, self.CFG)
        self.assertEqual(r["reason"], "Fresh zone filter: price already traded in this zone 10 candle(s) before the legin")
        self.assertTrue(evaluate(cs, 20, dict(self.CFG, fresh_zone_filter=False))["ok"])

    def test_spread_on_entry_moves_limit_toward_market_only_when_ticked(self):
        from .patterns import order_levels
        self.assertEqual(order_levels(True, 105, 103, 2, {}, 0.5)[0], 105)
        self.assertEqual(order_levels(True, 105, 103, 2, {"entry_add_spread": True}, 0.5), (105.5, 103, 110.5))
        self.assertEqual(order_levels(False, 105, 103, 2, {"entry_add_spread": True}, 0.5), (102.5, 105, 97.5))

    def test_per_ticker_buffers_use_each_tickers_own_unit(self):
        from .patterns import order_levels, buffer_unit
        self.assertEqual(buffer_unit("EURUSD"), ("pips", 0.0001))
        self.assertEqual(buffer_unit("USDJPY"), ("pips", 0.01))
        self.assertEqual(buffer_unit("XAUUSD"), ("USD", 1))
        self.assertEqual(buffer_unit("BTCUSD"), ("USD", 1))
        self.assertEqual(buffer_unit("US100"), ("points", 1))
        cfg = {"symbol_buffers": {"EURUSD": {"entry": 1.5, "sl": 2}, "US100": {"entry": 5, "sl": 10}}}
        limit, sl, tp = order_levels(True, 1.1000, 1.0990, 2, cfg, 0.0, "EURUSD")
        self.assertAlmostEqual(limit, 1.10015); self.assertAlmostEqual(sl, 1.0988)
        self.assertAlmostEqual(tp, limit + 2 * (limit - sl))
        self.assertEqual(order_levels(False, 21010, 21000, 2, cfg, 0.0, "US100")[:2], (20995, 21020))
        self.assertEqual(order_levels(True, 105, 103, 2, cfg, 0.0, "XAUUSD")[:2], (105, 103))
        self.assertEqual(order_levels(True, 105, 103, 2, dict(cfg, symbol_buffers_enabled=False), 0.0, "US100")[:2], (105, 103))


class OrderLifecycleTest(unittest.TestCase):
    def test_stop_closer_than_broker_minimum_is_widened_and_target_keeps_its_multiple(self):
        from .orders import widen_stop
        signal, note = widen_stop(SIGNAL, dict(INFO, slDistance=5))  # 5 points = 0.05; zone risk is only 0.02
        self.assertEqual((signal["limit"], signal["sl"], signal["tp"]), (43.62, 43.57, 43.72))
        self.assertIn("broker minimum", note)
        self.assertEqual(order_prices(signal, dict(INFO, slDistance=5), QUOTE, 100), (43.62, 43.57, 43.72))

    def test_stop_already_wide_enough_is_left_alone(self):
        from .orders import widen_stop
        self.assertEqual(widen_stop(SIGNAL, dict(INFO, slDistance=2)), (SIGNAL, None))

    def test_unfilled_limit_expires_after_the_chosen_number_of_candles(self):
        from .orders import expiry_reason
        self.assertIsNone(expiry_reason("BUY", 0.02, 359, 60, 43.72, QUOTE, 100, candles=6))
        self.assertEqual(expiry_reason("BUY", 0.02, 360, 60, 43.72, QUOTE, 100, candles=6), "Expired: not filled within 6 candles")

    def test_unfilled_limit_expires_when_price_runs_one_and_a_half_r_away(self):
        from .orders import expiry_reason
        q = dict(QUOTE, ask=43.76)
        self.assertIsNone(expiry_reason("BUY", 0.02, 10, 60, 43.74, q, 100, candles=6, runaway_r=1.5))
        self.assertIn("1.5R", expiry_reason("BUY", 0.02, 10, 60, 43.72, q, 100, candles=6, runaway_r=1.5))
        self.assertIn("1.5R", expiry_reason("SELL", 0.02, 10, 60, 43.73, dict(QUOTE, bid=43.69), 100, runaway_r=1.5))
        self.assertIsNone(expiry_reason("BUY", 0.02, 10, 60, 43.72, q, 100, candles=6))  # runaway box unticked

    def test_exit_reason_is_read_from_where_the_trade_closed(self):
        from .orders import exit_reason
        self.assertEqual(exit_reason("BUY", 43.66, 43.60, 43.66), "TP hit")
        self.assertEqual(exit_reason("BUY", 43.59, 43.60, 43.66), "SL hit")
        self.assertEqual(exit_reason("SELL", 43.90, 43.90, 43.60), "SL hit")
        self.assertEqual(exit_reason("SELL", 43.60, 43.90, 43.60), "TP hit")
        self.assertEqual(exit_reason("BUY", 43.63, 43.60, 43.66), "Closed manually")

    def test_fallback_min_stop_only_applies_when_sl_is_missing(self):
        from .orders import fallback_min_stop
        # Existing SL is never touched, even if tighter than broker minimum
        self.assertEqual(fallback_min_stop(SIGNAL, dict(INFO, slDistance=5)), (SIGNAL, None))
        # Missing SL gets broker minimum distance (5 points = 0.05) and keeps existing valid TP
        s, note = fallback_min_stop({"side": "BUY", "limit": 43.62, "sl": None, "tp": 43.75}, dict(INFO, slDistance=5))
        self.assertEqual((s["limit"], s["sl"], s["tp"]), (43.62, 43.57, 43.75))
        self.assertIn("No stop loss set", note)
        # Missing SL and missing TP computes TP from default R:R
        s2, _ = fallback_min_stop({"side": "SELL", "limit": 43.80, "sl": 0, "tp": None}, dict(INFO, slDistance=5), default_rr=2.0)
        self.assertEqual((s2["limit"], s2["sl"], s2["tp"]), (43.80, 43.85, 43.70))

    def test_position_fallback_sl_prefers_valid_intended_sl_else_broker_min(self):
        from .orders import position_fallback_sl
        sl, note = position_fallback_sl("SELL", 41.398, 41.42, dict(INFO, digits=3, slDistance=10), {"bid": 41.380, "ask": 41.385, "time": 100}, 100)
        self.assertEqual(sl, 41.42)
        self.assertIn("restored intended", note)
        # If no intended SL (or already breached), falls back to broker minimum distance from entry/market
        sl2, note2 = position_fallback_sl("SELL", 41.398, None, dict(INFO, digits=3, slDistance=10), {"bid": 41.380, "ask": 41.385, "time": 100}, 100)
        self.assertEqual(sl2, 41.408)
        self.assertIn("broker minimum", note2)

    def test_fill_details_reads_order_and_position_when_deal_is_absent(self):
        from .orders import fill_details
        event = ProtoOAExecutionEvent(ctidTraderAccountId=1, executionType=ProtoOAExecutionType.Value("ORDER_FILLED"))
        event.order.orderId = 123
        event.order.positionId = 77
        event.order.executionPrice = 43.62
        event.order.utcLastUpdateTimestamp = 1700000000000
        self.assertEqual(fill_details(event), {"position_id": "77", "price": 43.62, "ts": 1700000000000})
