"""Check the new wire behavior without leaving the process."""
import io
import json
import unittest
from unittest.mock import patch

from instabox_gateway.errors import GatewayError
from instabox_gateway.upstream import Upstream


class TransportTests(unittest.TestCase):
    def request(self, method, path, reply, status=200, **kwargs):
        response = io.BytesIO(json.dumps(reply).encode() if reply else b"")
        response.code = status
        with patch("urllib.request.build_opener") as build:
            build.return_value.open.return_value = response
            result = Upstream().request("ibk_local", method, path, **kwargs)
            self.headers = dict(build.return_value.open.call_args.args[0].header_items())
            return result

    def test_keepalive_for_extended_timeout_only(self):
        path = "/v1/machines/m_x/exec"
        for timeout in (120, 121, 600):
            body = {"cmd": "pwd", "timeoutSeconds": timeout}
            self.request("POST", path, {"exitCode": 0}, body=body)
            self.assertEqual("X-instabox-exec-keepalive" in self.headers, timeout > 120)
        data = {"status": 403, "error": {"code": "missing_scope", "message": "secret"}}
        with self.assertRaises(GatewayError) as result:
            self.request("POST", path, data, body=body)
        self.assertEqual((result.exception.code, result.exception.status), ("missing_scope", 403))
        self.assertNotIn("secret", json.dumps(result.exception.public()))

    def test_payment_failures_are_specific_only_on_new_management_operations(self):
        for route, expected in [("/v1/machines", "spend_limit_reached"),
                                ("/v1/machines/m_x/resume", "upstream_rejected")]:
            with self.assertRaises(GatewayError) as caught:
                self.request("POST", route, {"error": {"code": "spend_limit_reached", "message": "secret"}}, 402)
            self.assertEqual((caught.exception.status, caught.exception.code, caught.exception.outcome),
                             (402, expected, "FAILED"))
            self.assertNotIn("secret", json.dumps(caught.exception.public()))

    def test_cancel_and_patch_outcomes(self):
        route = "/v1/gpu-queue/gq_x"
        self.assertEqual(self.request("DELETE", route, None, 204), (204, {}))
        for method in ("PATCH", "DELETE"):
            with self.assertRaises(GatewayError) as result:
                self.request(method, route, {"error": {"code": "private_error"}}, 503)
            self.assertEqual(result.exception.outcome, "UNKNOWN")
            self.assertEqual(result.exception.code, "upstream_rejected")
