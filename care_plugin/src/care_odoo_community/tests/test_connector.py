import pickle
from unittest import mock

import requests
from django.test import SimpleTestCase
from rest_framework.exceptions import ValidationError

from care_odoo_community.connector.connector import OdooConnectionError, OdooConnector, OdooError


def odoo_answer(status=200, body=None):
    answer = mock.Mock(ok=status < 400, status_code=status, reason="Bad Request", text="{}")
    answer.json.return_value = body or {}
    return answer


class CallApiTests(SimpleTestCase):
    def request(self, **kwargs):
        return mock.patch("care_odoo_community.connector.connector.requests.request", **kwargs)

    def body_sent(self, data, method):
        """The body requests puts on the wire for this call."""
        with self.request(return_value=odoo_answer()) as request:
            OdooConnector.call_api("api/endpoint", data, method)
        self.assertEqual(request.call_args.args[0], method)
        sent = requests.Request(method, "http://odoo.test/api/endpoint", json=request.call_args.kwargs["json"])
        return sent.prepare().body

    def test_get_sends_no_body(self):
        self.assertIsNone(self.body_sent({}, "GET"))
        # Odoo's GET routes read only the query string
        self.assertIsNone(self.body_sent({"journal_type": "credit"}, "GET"))

    def test_other_methods_send_their_data_as_before(self):
        self.assertEqual(self.body_sent({}, "POST"), b"{}")
        self.assertEqual(self.body_sent({"x_care_id": "1"}, "POST"), b'{"x_care_id": "1"}')
        self.assertEqual(self.body_sent({"reason": "late"}, "PUT"), b'{"reason": "late"}')

    def test_a_broken_connection_is_a_connection_error(self):
        for failure in (
            requests.exceptions.ChunkedEncodingError("Connection broken: Connection reset by peer"),
            requests.exceptions.ConnectionError("Connection refused"),
            requests.exceptions.ReadTimeout("Read timed out"),
        ):
            with (
                self.subTest(failure=type(failure).__name__),
                self.request(side_effect=failure),
                self.assertLogs("care_odoo_community.connector.connector", "ERROR"),
                self.assertRaises(OdooConnectionError) as raised,
            ):
                OdooConnector.call_api("api/endpoint", {}, "GET")
            # Still the ValidationError callers catch
            self.assertIsInstance(raised.exception, ValidationError)

    def test_odoo_refusing_is_not_a_connection_error(self):
        with (
            self.request(return_value=odoo_answer(400, {"message": "Invalid credentials"})),
            self.assertLogs("care_odoo_community.connector.connector", "ERROR"),
            self.assertRaisesMessage(ValidationError, "Invalid credentials") as raised,
        ):
            OdooConnector.call_api("api/endpoint", {}, "GET")
        self.assertNotIsInstance(raised.exception, OdooConnectionError)
        self.assertEqual(raised.exception.http_status, 400)

    def test_the_reason_reaches_the_screen(self):
        # Care's screens skip a bare list, which is what a plain text turns into
        error = OdooError("No open cash session")
        self.assertEqual((error.detail, str(error)), ({"detail": "No open cash session"}, "No open cash session"))
        self.assertEqual(str(pickle.loads(pickle.dumps(OdooConnectionError("down")))), "down")

    def test_the_password_is_never_logged(self):
        with (
            self.request(return_value=odoo_answer(body={"name": "Asha"})) as request,
            self.assertLogs("care_odoo_community.connector.connector", "INFO") as logs,
        ):
            OdooConnector.call_api("api/endpoint", {"reason": "late"})
            sent = request.call_args.kwargs["headers"]["Authorization"]
            self.assertTrue(sent.startswith("Basic "))
            shown = "\n".join(logs.output)
            self.assertNotIn(sent.removeprefix("Basic "), shown)
            self.assertNotIn("late", shown)

            logs.output.clear()
            OdooConnector.call_api("api/endpoint", {"phone": "99"})
            self.assertNotIn("99", "\n".join(logs.output))
            self.assertNotIn("Asha", "\n".join(logs.output))

    def test_download(self):
        answer = odoo_answer()
        answer.content = b"%PDF"
        with self.request(return_value=answer):
            self.assertEqual(OdooConnector.download("api/file"), b"%PDF")
        with (
            self.request(return_value=odoo_answer(404, {"message": "Payslip not found"})),
            self.assertLogs("care_odoo_community.connector.connector", "ERROR"),
            self.assertRaisesMessage(ValidationError, "Payslip not found"),
        ):
            OdooConnector.download("api/file")

    def test_no_redirect_and_no_sensitive_query_in_logs(self):
        with (
            self.request(return_value=odoo_answer(302)) as request,
            self.assertLogs("care_odoo_community.connector.connector", "ERROR") as logs,
            self.assertRaises(OdooError),
        ):
            OdooConnector.call_api("api/session?x_care_id=private", {}, "GET")
        self.assertIs(request.call_args.kwargs["allow_redirects"], False)
        self.assertNotIn("private", str(logs.output))

    def test_non_json_and_negative_acknowledgements_fail(self):
        html = odoo_answer()
        html.json.side_effect = ValueError("html")
        for response in (html, odoo_answer(body={"success": False}), odoo_answer(body=[1])):
            with self.request(return_value=response), self.assertRaises(OdooError):
                OdooConnector.call_api("api/endpoint", {})
