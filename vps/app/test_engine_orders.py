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
        self.deferred = Deferred()
        engine = self.engine
        engine.pending_orders.clear()
        engine.quotes.clear()
        engine.quotes["LTCUSD"] = QUOTE.copy()
        engine.symbols["LTCUSD"] = dict(INFO, id=2)
        engine.CFG["volume_lots"] = 0.1

        class Storage:
            rowcount = 0
            def execute(inner, sql, args):
                if sql.startswith("update signals"):
                    status, note, order_id, signal_id = args
                    self.assertEqual(signal_id, 3)
                    if "and status in" not in sql or self.row["status"] in ("pending", "submitting", "unknown"):
                        self.row.update(status=status, note=note, order_id=order_id or self.row["order_id"])
                        inner.rowcount = 1
                    else:
                        inner.rowcount = 0
                return inner
            def fetchone(inner):
                return (3,) if self.row["order_id"] else None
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


if __name__ == "__main__":
    unittest.main()