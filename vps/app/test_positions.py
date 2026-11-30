import unittest
from datetime import datetime, timezone
from ctrader_open_api.messages.OpenApiModelMessages_pb2 import ProtoOAPosition
from .positions import floating_pnl, position_rows, bar_start, bar_end


def ms(*a):
    return int(datetime(*a, tzinfo=timezone.utc).timestamp() * 1000)


class PnlTest(unittest.TestCase):
    def test_buy_closes_at_bid(self):
        # 0.10 lot gold = 10 oz (1000 cents); bid 2390 vs entry 2385 -> +50
        px, pnl = floating_pnl("BUY", 2385.0, 1000, {"bid": 2390.0, "ask": 2390.5})
        self.assertEqual(px, 2390.0); self.assertAlmostEqual(pnl, 50.0)

    def test_sell_closes_at_ask(self):
        px, pnl = floating_pnl("SELL", 2385.0, 1000, {"bid": 2390.0, "ask": 2390.5})
        self.assertEqual(px, 2390.5); self.assertAlmostEqual(pnl, -55.0)

    def test_no_quote_gives_no_pnl(self):
        self.assertEqual(floating_pnl("BUY", 1.1, 1000, None), (None, None))

    def test_position_mapping_scales_money_and_lots(self):
        p = ProtoOAPosition(positionId=7, positionStatus=1, swap=-125, price=43.6, moneyDigits=2, commission=-30)
        p.tradeData.symbolId = 2; p.tradeData.volume = 1000; p.tradeData.tradeSide = 2; p.tradeData.label = "LBL"
        row = position_rows([p], {2: "LTCUSD"}, {"LTCUSD": {"lotSize": 10000}})["7"]
        self.assertEqual((row["symbol"], row["side"], row["lots"], row["swap"], row["commission"]), ("LTCUSD", "SELL", 0.1, -1.25, -0.3))


class MonthBarTest(unittest.TestCase):
    def test_monthly_bar_spans_calendar_month(self):
        s = bar_start("MN1", 0, ms(2026, 12, 15, 9))
        self.assertEqual(s, ms(2026, 12, 1)); self.assertEqual(bar_end("MN1", 0, s), ms(2027, 1, 1))

    def test_fixed_timeframe_bar(self):
        self.assertEqual(bar_start("M5", 300, ms(2026, 1, 1, 0, 7)), ms(2026, 1, 1, 0, 5))
