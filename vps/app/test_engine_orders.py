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
        self.row = {"status": "pending", "note": "", "order_id": None}
        self.sent = []
        self.closed = []
        self.ttl_rows = []
        for store in (engine_mod := self.engine).cancel_sent, engine_mod.cancel_notes, engine_mod.cancel_failed, engine_mod.ttl_closest, engine_mod.order_notes:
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
                elif sql.startswith("update signals set note="):
                    self.row["note"] = args[0]
                elif sql.startswith("update signals set exit_price="):
                    self.closed.append(args)
                elif sql.startswith("select id, side, sl, tp"):
                    inner.one = (3, "BUY", 43.60, 43.66)
                return inner
            one = None
            def fetchone(inner):
                return inner.one or ((3,) if self.row["order_id"] else None)
            def fetchall(inner):
                return self.ttl_rows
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


if __name__ == "__main__":
    unittest.main()