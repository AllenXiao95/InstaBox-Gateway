"""Synthetic monthly and machine usage. No credentials or billing writes."""
import json
import unittest
from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock

from instabox_gateway.billing import usage
from instabox_gateway.errors import GatewayError


class BillingTests(unittest.TestCase):
    def setUp(self):
        self.g = Mock(lock=RLock())
        self.ctx = SimpleNamespace(org="org_test")
        self.g.context.return_value = self.ctx
        self.q = {"accountId": "a_test"}

    def test_period_and_breakdowns_drop_metadata_without_rounding(self):
        rated = "2026-12-12T10:00:00Z"
        starts = dict(windows=[dict(window="hour", included=100, used=10, charge=False, token="private")],
                      extraStarts="fail", nextStartUSD="0.0500", extraMonthUSD="private")
        cost = dict(costUSD="0.4500", chargedUSD=0, creditsUSD=False, runtimeUSD=float("inf"),
                    starts=starts, ratedUntil=rated, payUrl="private", storageUSD={"token": "private"},
                    gpu=[dict(type="l4", gpuHours=1.5, model="NVIDIA L4", usd="0.40", metadata="private")],
                    macos=[dict(pool="mac", macHours=0, usd=0, docs="private")])
        self.g._call.return_value = (200, dict(org=dict(id="org_test", name="private", tier="pro"),
                                               limits=dict(maxMachines=50, vault="private"), cost=cost))
        data = usage(self.g, self.q)
        self.g._call.assert_called_once_with(self.ctx, "GET", "/v1/usage", query={})
        self.g._current.assert_called_once_with(self.ctx)
        self.assertNotIn("private", json.dumps(data, allow_nan=False))
        self.assertEqual(data["org"], {"tier": "pro"})
        self.assertEqual(data["limits"], {"maxMachines": 50})
        row = data["cost"]
        self.assertEqual((row["costUSD"], row["chargedUSD"], row["ratedUntil"]), ("0.4500", 0, rated))
        self.assertNotIn("creditsUSD", row)
        self.assertEqual(row["gpu"][0]["usd"], "0.40")
        self.assertEqual(row["starts"]["windows"][0]["charge"], False)
        self.assertNotIn("costUSD", row["starts"])

    def test_machines_pass_only_pagination_and_dates_preserve_list_prices(self):
        window = {"from": "2026-11-01T00:00:00Z", "to": "2026-12-01T00:00:00Z"}
        price = dict(id="m_1", name="Run-1", runningSeconds=12, free=False, computeUSD="0.4500",
                     diskUSD=0.52, egressUSD=0, deletedAt=window["to"])
        self.g._call.return_value = 200, dict(window, total=5, machines=[dict(price, metadata={"key": "private"})])
        page = usage(self.g, dict(self.q, **window, offset="4", limit="2"), machines=True)
        self.assertEqual(page, dict(window, total=5, machines=[price]))
        self.g._call.assert_called_once_with(self.ctx, "GET", "/v1/usage/machines",
                                            query=dict(window, offset=4, limit=2))

    def test_invalid_filters_never_forwarded(self):
        for params in [{"offset": "-1"}, {"limit": "0"}, {"limit": True}, {"offset": "1.5"},
                       {"org": "other"}, {"metadata": "person:secret"}, {"to": "2026-02-31T00:00:00Z"},
                       {"from": "2025-01-01T00:00:00Z", "to": "2026-02-01T00:00:00Z"}]:
            with self.subTest(params=params), self.assertRaises(GatewayError):
                usage(self.g, {**self.q, **params}, machines=True)
        with self.assertRaises(GatewayError):
            usage(self.g, {})
        self.g.context.side_effect = GatewayError("account_disabled", 409)
        with self.assertRaisesRegex(GatewayError, "account_disabled"):
            usage(self.g, self.q)
        self.g._call.assert_not_called()

    def test_mismatched_org_or_changed_account_never_returns_a_bill(self):
        self.g._call.return_value = 200, dict(org=dict(id="other"), cost={"costUSD": 999})
        with self.assertRaisesRegex(GatewayError, "identity_mismatch"):
            usage(self.g, self.q)
        self.g._current.side_effect = GatewayError("credential_changed", 409)
        with self.assertRaisesRegex(GatewayError, "credential_changed"):
            usage(self.g, self.q)
