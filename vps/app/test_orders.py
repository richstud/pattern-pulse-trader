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