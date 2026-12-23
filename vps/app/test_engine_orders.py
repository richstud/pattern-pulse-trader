"""Submission/async event regression tests; fake transport/storage, real cTrader protobufs."""
import importlib
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
from contextlib import contextmanager
from twisted.internet.defer import Deferred
from twisted.python.failure import Failure
from ctrader_open_api.messages.OpenApiCommonMessages_pb2 import ProtoMessage
from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOAExecutionEvent, ProtoOAOrderErrorEvent, ProtoOAErrorRes
from ctrader_open_api.messages.OpenApiModelMessages_pb2 import ProtoOAExecutionType
from .test_orders import INFO, SIGNAL, QUOTE


def envelope(message, clientMsgId=""):
    if isinstance(message, ProtoOAExecutionEvent) and message.HasField("order"):
        message.order.orderType = 2  # LIMIT
        message.order.orderStatus = 1  # accepted (executionType determines the tested event)
        message.order.tradeData.symbolId = 2
        message.order.tradeData.volume = 10
        message.order.tradeData.tradeSide = 1
    return ProtoMessage(payloadType=message.payloadType, payload=message.SerializeToString(), clientMsgId=clientMsgId)


class SubmissionFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The engine's production entrypoint is not run and no credentials or network are used.
        cls.temp = tempfile.TemporaryDirectory()
        cls.previous_cwd = os.getcwd()
        os.chdir(cls.temp.name)
        with open("config.yaml", "w") as f:
            f.write("atr_period: 14\nwatchlist: {}\nvolume_lots: 0.1\n")
        cls.db_stub = types.ModuleType("app.db")
        cls.modules_patch = patch.dict(sys.modules, {"app.db": cls.db_stub})
        cls.modules_patch.start()
        with patch.dict(os.environ, {"CTRADER_ACCOUNT_ID": "1", "CTRADER_ENV": "demo"}):
            cls.engine = importlib.import_module(".engine", __package__)
        os.chdir(cls.previous_cwd)

    @classmethod
    def tearDownClass(cls):
        cls.modules_patch.stop()
        cls.temp.cleanup()

    def setUp(self):
        self.row = {"status": "pending", "note": "", "order_id": None, "position_id": None, "fill_price": None, "filled_at": None, "sl": 43.60, "tp": 43.66, "limit": 43.62}
        self.sent = []
        self.closed = []
        self.ttl_rows = []
        for store in (engine_mod := self.engine).cancel_sent, engine_mod.cancel_notes, engine_mod.cancel_failed, engine_mod.ttl_closest, engine_mod.order_notes, engine_mod.sl_amend_sent, engine_mod.open_positions:
            store.clear()
        self.deferred = Deferred()
        engine = self.engine
        engine.pending_orders.clear()
        engine.quotes.clear()
        engine.quotes["LTCUSD"] = QUOTE.copy()
        engine.symbols["LTCUSD"] = dict(INFO, id=2)
        engine.CFG["volume_lots"] = 0.1

        class Storage:
            rowcount = 0
            def execute(inner, sql, args=()):
                if sql.startswith("update signals set status="):
                    status, note, order_id, signal_id = args
                    self.assertEqual(signal_id, 3)
                    if "and status in" not in sql or self.row["status"] in ("pending", "submitting", "unknown"):
                        self.row.update(status=status, note=note, order_id=order_id or self.row["order_id"])
                        inner.rowcount = 1
                    else:
                        inner.rowcount = 0
                elif sql.startswith("update signals set sl=%s, tp=%s"):
                    self.row["sl"], self.row["tp"] = args[0], args[1]
                elif sql.startswith("update signals set position_id=coalesce("):
                    pid, price, ts = args[0], args[1], args[2]
                    self.row["position_id"] = pid or self.row["position_id"]
                    self.row["fill_price"] = price if self.row["fill_price"] is None else self.row["fill_price"]
                    self.row["filled_at"] = ts if self.row["filled_at"] is None else self.row["filled_at"]
                    if "status=case when status='accepted'" in sql and self.row["status"] == "accepted":
                        self.row["status"] = "filled"
                elif sql.startswith("update signals set position_id=%s"):
                    pid, price, ts = args[0], args[1], args[2]
                    self.row["position_id"] = pid
                    self.row["fill_price"] = price if self.row["fill_price"] is None else self.row["fill_price"]
                    self.row["filled_at"] = ts if self.row["filled_at"] is None else self.row["filled_at"]
                    if self.row["status"] == "accepted":
                        self.row["status"] = "filled"
                elif sql.startswith("update signals set status='filled'"):
                    self.row["status"] = "filled"
                    self.row["fill_price"] = args[0] if self.row["fill_price"] is None else self.row["fill_price"]
                    self.row["filled_at"] = args[1] if self.row["filled_at"] is None else self.row["filled_at"]
                elif sql.startswith("update signals set note=case"):
                    self.row["note"] = f"{self.row['note']} · {args[0]}" if self.row["note"] else args[0]
                elif sql.startswith("update signals set note="):
                    self.row["note"] = args[0]
                elif sql.startswith("update signals set exit_price="):
                    self.closed.append(args)
                elif sql.startswith("select id, status, sl from signals where position_id="):
                    inner.one = (3, self.row["status"], self.row["sl"]) if self.row["position_id"] == args[0] else False
                elif sql.startswith("select id, status, limit_price, sl, tp from signals"):
                    inner.rows = [(3, self.row["status"], self.row["limit"], self.row["sl"], self.row["tp"])] if self.row["position_id"] is None and self.row["status"] in ("accepted", "filled", "partially_filled") else []
                elif sql.startswith("select id, side, sl, tp"):
                    inner.one = (3, "BUY", 43.60, 43.66) if (self.row["position_id"] is None or self.row["position_id"] == args[0]) else None
                elif sql.startswith("select position_id, extract"):
                    inner.rows = [(self.row["position_id"], 1000)] if self.row["position_id"] and self.row["status"] in ("filled", "partially_filled") else []
                elif sql.startswith("select id, order_id, extract"):
                    inner.rows = [(3, self.row["order_id"], 1000)] if self.row["order_id"] and self.row["position_id"] is None and self.row["status"] in ("accepted", "filled", "partially_filled") else []
                return inner
            one = None
            rows = None
            def fetchone(inner):
                if inner.one is False:
                    return None
                return inner.one or ((3,) if self.row["order_id"] else None)
            def fetchall(inner):
                return inner.rows if inner.rows is not None else self.ttl_rows
        @contextmanager
        def conn():
            yield Storage()
        def send(req, **kwargs):
            self.sent.append((req, kwargs))
            return self.deferred
        self.patches = [patch.object(engine.db, "conn", conn, create=True),
                        patch.object(engine.client, "send", send), patch.object(engine.time, "time", return_value=100)]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def submit(self):
        self.engine.place(3, "LTCUSD", dict(SIGNAL, code="DBR"))

    def event(self, name):
        event = ProtoOAExecutionEvent(ctidTraderAccountId=1, executionType=ProtoOAExecutionType.Value(name))
        event.order.orderId = 123
        event.order.clientOrderId = "LBL-3"
        return envelope(event, clientMsgId="LBL-3")

    def test_crypto_request_confirmation_and_async_fill_read_back(self):
        self.submit()
        self.assertEqual(self.row["status"], "submitting")
        request, options = self.sent[0]
        self.assertEqual(request.volume, 10)
        self.assertEqual((request.limitPrice, request.stopLoss, request.takeProfit), (43.62, 43.60, 43.66))
        self.assertEqual(options["clientMsgId"], "LBL-3")
        self.deferred.callback(self.event("ORDER_ACCEPTED"))
        self.assertEqual(self.row["status"], "accepted")
        self.assertEqual(self.row["order_id"], "123")
        self.assertIn("Broker order #123", self.row["note"])
        self.engine.on_message(None, self.event("ORDER_FILLED"))
        self.assertEqual(self.row["status"], "filled")

    def test_broker_order_error_reaches_saved_status_and_note(self):
        self.submit()
        error = ProtoOAOrderErrorEvent(ctidTraderAccountId=1, errorCode="TRADING_BAD_VOLUME", description="Below minimum")
        self.deferred.callback(envelope(error, clientMsgId="LBL-3"))
        self.assertEqual(self.row["status"], "rejected")
        self.assertEqual(self.row["note"], "TRADING_BAD_VOLUME: Below minimum")

    def test_local_invalid_prices_never_call_broker(self):
        self.engine.place(3, "LTCUSD", dict(SIGNAL, sl=43.62, code="DBR"))
        self.assertEqual(self.row["status"], "rejected")
        self.assertIn("INVALID_STOPS", self.row["note"])
        self.assertEqual(self.sent, [])

    def test_general_error_without_account_id_is_not_ignored(self):
        self.submit()
        error = ProtoOAErrorRes(errorCode="INVALID_STOPS", description="Too close")
        self.deferred.callback(envelope(error, clientMsgId="LBL-3"))
        self.assertEqual(self.row["status"], "rejected")
        self.assertEqual(self.row["note"], "INVALID_STOPS: Too close")

    def test_timeout_is_unknown_and_does_not_resubmit(self):
        self.submit()
        self.deferred.errback(Failure(TimeoutError("No reply")))
        self.assertEqual(self.row["status"], "unknown")
        self.assertEqual(len(self.sent), 1)
        # A late real acknowledgement resolves the uncertainty through clientOrderId.
        self.engine.on_message(None, self.event("ORDER_ACCEPTED"))
        self.assertEqual(self.row["status"], "accepted")

    def test_timeout_cannot_overwrite_async_fill(self):
        self.submit()
        self.engine.on_message(None, self.event("ORDER_FILLED"))
        self.deferred.errback(Failure(TimeoutError("Late timeout")))
        self.assertEqual(self.row["status"], "filled")

    def test_foreign_account_event_is_ignored(self):
        self.submit()
        event = ProtoOAExecutionEvent(ctidTraderAccountId=2, executionType=ProtoOAExecutionType.Value("ORDER_ACCEPTED"))
        event.order.orderId = 123
        event.order.clientOrderId = "LBL-3"
        self.engine.on_message(None, envelope(event))
        self.assertEqual(self.row["status"], "submitting")

    def test_socket_loss_exits_for_docker_without_resubmitting(self):
        from twisted.internet.error import ConnectionDone, ConnectionLost
        for error in (ConnectionDone, ConnectionLost):
            with self.subTest(error=error.__name__):
                self.engine.ready = True
                self.row["status"] = "submitting"
                self.engine.pending_orders["LBL-3"] = 3
                self.engine.seed_queue.append("queued history")
                self.engine.cur_bar[("LTCUSD", "M1")] = {"t": 1}
                self.engine.quotes["LTCUSD"] = QUOTE.copy()
                with patch.object(self.engine, "beat") as beat, \
                     patch.object(self.engine.os, "_exit") as exit_process, \
                     patch.object(self.engine.reactor, "callLater") as later:
                    self.engine.on_disconnected(None, Failure(error()))
                exit_process.assert_called_once_with(1)
                later.assert_not_called()
                self.assertFalse(self.engine.ready)
                self.assertEqual(self.engine.seed_queue, [])
                self.assertEqual(self.engine.cur_bar, {})
                self.assertEqual(self.engine.quotes, {})
                self.assertEqual(self.engine.pending_orders, {})
                self.assertEqual(self.row["status"], "unknown")
                self.assertIn("check cTrader before retrying", self.row["note"])
                self.assertEqual(self.sent, [])
                self.assertFalse(beat.call_args.args[0])
                self.assertIn("restarting engine automatically", beat.call_args.args[1])

    def test_disconnect_storage_failure_still_exits(self):
        self.engine.pending_orders["LBL-3"] = 3
        with patch.object(self.engine, "beat"), \
             patch.object(self.engine, "update_order", side_effect=RuntimeError("DB unavailable")), \
             patch.object(self.engine.os, "_exit") as exit_process:
            self.engine.on_disconnected(None, "socket lost")
        exit_process.assert_called_once_with(1)
        self.assertEqual(self.engine.pending_orders, {})

    def working_limit(self, age):
        self.engine.ready = True
        self.addCleanup(setattr, self.engine, "ready", False)
        self.engine.CFG.update(order_ttl_enabled=True, order_ttl_candles=6, order_ttl_runaway=True)
        self.row.update(status="accepted", order_id="123")
        self.ttl_rows = [(3, "LTCUSD", "M1", "BUY", 43.62, 43.60, "123", age)]

    def test_limit_younger_than_six_candles_is_left_working(self):
        self.working_limit(359.0)
        self.engine.check_ttl()
        self.assertEqual(self.sent, [])

    def test_expired_limit_is_cancelled_only_when_the_broker_confirms(self):
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOACancelOrderReq
        self.working_limit(360.0)
        self.engine.check_ttl()
        request, options = self.sent[0]
        self.assertIsInstance(request, ProtoOACancelOrderReq)
        self.assertEqual((request.orderId, options["clientMsgId"]), (123, "TTL-3"))
        self.assertEqual(self.row["status"], "accepted")
        self.engine.check_ttl()
        self.assertEqual(len(self.sent), 1)  # one cancel request, not one per check
        self.deferred.callback(self.event("ORDER_CANCELLED"))
        self.assertEqual(self.row["status"], "cancelled")
        self.assertEqual(self.row["note"], "Expired: not filled within 6 candles")

    def test_order_expiry_switched_off_never_cancels(self):
        self.working_limit(99999.0)
        self.engine.CFG["order_ttl_enabled"] = False
        self.engine.check_ttl()
        self.assertEqual(self.sent, [])

    def test_refused_cancel_never_marks_the_trade_rejected(self):
        self.working_limit(360.0)
        self.engine.check_ttl()
        refusal = ProtoOAOrderErrorEvent(ctidTraderAccountId=1, errorCode="ORDER_NOT_FOUND", description="gone", orderId=123)
        self.engine.on_message(None, envelope(refusal, clientMsgId="TTL-3"))
        self.deferred.callback(envelope(refusal, clientMsgId="TTL-3"))
        self.assertEqual(self.row["status"], "accepted")
        self.assertIn("refused the cancel", self.row["note"])
        self.engine.cancel_sent.clear()
        self.engine.check_ttl()
        self.assertEqual(len(self.sent), 1)

    def test_widened_stop_is_sent_and_explained_when_auto_pad_is_on(self):
        self.engine.symbols["LTCUSD"]["slDistance"] = 5
        self.engine.CFG["sl_auto_pad_min"] = True
        self.submit()
        request, _ = self.sent[0]
        self.assertEqual((request.limitPrice, request.stopLoss, request.takeProfit), (43.62, 43.57, 43.72))
        self.deferred.callback(self.event("ORDER_ACCEPTED"))
        self.assertIn("Stop widened", self.row["note"])

    def test_tight_stop_is_rejected_locally_when_auto_pad_is_off(self):
        self.engine.symbols["LTCUSD"]["slDistance"] = 5
        self.engine.CFG["sl_auto_pad_min"] = False
        self.submit()
        self.assertEqual(self.sent, [])
        self.assertIn("slDistance below broker minimum", self.row["note"])

    def test_take_profit_exit_is_saved_with_price_reason_and_pnl(self):
        event = ProtoOAExecutionEvent(ctidTraderAccountId=1, executionType=ProtoOAExecutionType.Value("ORDER_FILLED"))
        for part in (event.order, event.position):
            part.tradeData.symbolId, part.tradeData.volume, part.tradeData.tradeSide = 2, 10, 2
        event.order.orderId, event.order.orderType, event.order.orderStatus = 555, 4, 2  # stop-loss/take-profit order
        event.position.positionId, event.position.positionStatus, event.position.swap = 77, 2, 0  # closed
        d = event.deal
        d.dealId, d.orderId, d.positionId, d.volume, d.filledVolume, d.symbolId = 9, 555, 77, 10, 10, 2
        d.createTimestamp, d.executionTimestamp, d.tradeSide, d.dealStatus, d.executionPrice = 1000, 2000, 2, 2, 43.66
        c = d.closePositionDetail
        c.entryPrice, c.grossProfit, c.swap, c.commission, c.balance, c.moneyDigits = 43.62, 400, 0, -20, 100000, 2
        self.row.update(status="filled", order_id="123")
        self.engine.on_message(None, ProtoMessage(payloadType=event.payloadType, payload=event.SerializeToString()))
        price, ts, reason, pnl, tag, closed, signal_id = self.closed[0]
        self.assertEqual((price, ts, reason, tag, closed, signal_id), (43.66, 2000, "TP hit", ",9,", True, 3))
        self.assertAlmostEqual(pnl, 3.80)
        self.assertEqual(self.row["status"], "filled")  # the entry order's own status row is not re-written as rejected/unknown

    def test_disconnect_does_not_overwrite_confirmed_fill(self):
        self.row.update(status="filled", order_id="123")
        self.engine.pending_orders["LBL-3"] = 3
        with patch.object(self.engine, "beat"), patch.object(self.engine.os, "_exit") as exit_process:
            self.engine.on_disconnected(None, "socket lost")
        self.assertEqual(self.row["status"], "filled")
        self.assertEqual(self.row["order_id"], "123")
        exit_process.assert_called_once_with(1)

    def test_missing_sl_at_submission_uses_broker_min_even_with_auto_pad_off(self):
        self.engine.symbols["LTCUSD"]["slDistance"] = 5
        self.engine.CFG["sl_auto_pad_min"] = False
        self.engine.place(3, "LTCUSD", {"side": "BUY", "limit": 43.62, "sl": None, "tp": 43.75, "code": "DBR"})
        request, _ = self.sent[0]
        self.assertEqual((request.limitPrice, request.stopLoss, request.takeProfit), (43.62, 43.57, 43.75))
        self.assertEqual(self.row["sl"], 43.57)

    def test_fill_without_deal_still_links_position_and_matches_later_exit(self):
        self.submit()
        fill = ProtoOAExecutionEvent(ctidTraderAccountId=1, executionType=ProtoOAExecutionType.Value("ORDER_FILLED"))
        fill.order.orderId = 123
        fill.order.clientOrderId = "LBL-3"
        fill.order.positionId = 77
        fill.order.executionPrice = 43.62
        fill.order.utcLastUpdateTimestamp = 1500
        self.engine.on_message(None, envelope(fill, clientMsgId="LBL-3"))
        self.assertEqual(self.row["status"], "filled")
        self.assertEqual(self.row["position_id"], "77")
        self.assertEqual(self.row["fill_price"], 43.62)
        # Later closing deal for position 77 matches the linked signal
        close = ProtoOAExecutionEvent(ctidTraderAccountId=1, executionType=ProtoOAExecutionType.Value("ORDER_FILLED"))
        for part in (close.order, close.position):
            part.tradeData.symbolId, part.tradeData.volume, part.tradeData.tradeSide = 2, 10, 2
        close.order.orderId, close.order.orderType, close.order.orderStatus = 555, 4, 2
        close.position.positionId, close.position.positionStatus, close.position.swap = 77, 2, 0
        d = close.deal
        d.dealId, d.orderId, d.positionId, d.volume, d.filledVolume, d.symbolId = 9, 555, 77, 10, 10, 2
        d.createTimestamp, d.executionTimestamp, d.tradeSide, d.dealStatus, d.executionPrice = 1000, 2000, 2, 2, 43.66
        c = d.closePositionDetail
        c.entryPrice, c.grossProfit, c.swap, c.commission, c.balance, c.moneyDigits = 43.62, 400, 0, -20, 100000, 2
        self.engine.on_message(None, ProtoMessage(payloadType=close.payloadType, payload=close.SerializeToString()))
        self.assertEqual(len(self.closed), 1)
        self.assertEqual(self.closed[0][2], "TP hit")

    def test_sync_open_positions_links_waiting_order_and_amends_sl_only_when_missing(self):
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOAAmendPositionSLTPReq
        self.row.update(status="accepted", order_id="123", position_id=None, sl=43.60, tp=43.66, limit=43.62)
        self.engine.open_positions["77"] = {
            "position_id": "77", "symbol": "LTCUSD", "side": "BUY", "entry": 43.62,
            "sl": None, "tp": 43.66, "label": "LBL", "comment": "DBR", "opened_at": 1500,
        }
        self.engine.sync_open_positions()
        self.assertEqual(self.row["status"], "filled")
        self.assertEqual(self.row["position_id"], "77")
        self.assertEqual(len(self.sent), 1)
        req, _ = self.sent[0]
        self.assertIsInstance(req, ProtoOAAmendPositionSLTPReq)
        self.assertEqual((req.positionId, req.stopLoss, req.takeProfit), (77, 43.60, 43.66))
        # Position that already has an SL is never amended
        self.sent.clear()
        self.engine.open_positions["77"]["sl"] = 43.58
        self.engine.sync_open_positions()
        self.assertEqual(self.sent, [])

    def test_backfill_closes_repairs_missing_position_link_by_order_id_and_records_exit(self):
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOADealListRes
        self.engine.ready = True
        self.engine.reconciled = True
        self.addCleanup(setattr, self.engine, "ready", False)
        self.addCleanup(setattr, self.engine, "reconciled", False)
        self.row.update(status="filled", order_id="123", position_id=None)
        self.engine.backfill_closes()
        self.assertEqual(len(self.sent), 1)
        res = ProtoOADealListRes(ctidTraderAccountId=1, hasMore=False)
        open_deal = res.deal.add()
        open_deal.dealId, open_deal.orderId, open_deal.positionId = 8, 123, 77
        open_deal.volume, open_deal.filledVolume, open_deal.symbolId = 10, 10, 2
        open_deal.createTimestamp, open_deal.executionTimestamp, open_deal.tradeSide, open_deal.dealStatus, open_deal.executionPrice = 1000, 1500, 1, 2, 43.62
        close_deal = res.deal.add()
        close_deal.dealId, close_deal.orderId, close_deal.positionId = 9, 555, 77
        close_deal.volume, close_deal.filledVolume, close_deal.symbolId = 10, 10, 2
        close_deal.createTimestamp, close_deal.executionTimestamp, close_deal.tradeSide, close_deal.dealStatus, close_deal.executionPrice = 1600, 2000, 2, 2, 43.66
        c = close_deal.closePositionDetail
        c.entryPrice, c.grossProfit, c.swap, c.commission, c.balance, c.moneyDigits = 43.62, 400, 0, -20, 100000, 2
        self.deferred.callback(ProtoMessage(payloadType=res.payloadType, payload=res.SerializeToString()))
        self.assertEqual(self.row["position_id"], "77")
        self.assertEqual(self.row["fill_price"], 43.62)
        self.assertEqual(len(self.closed), 1)
        self.assertEqual(self.closed[0][2], "TP hit")


if __name__ == "__main__":
    unittest.main()