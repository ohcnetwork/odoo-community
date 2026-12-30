import base64
import json
from datetime import date
from uuid import uuid4

from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingHttpCommon
from odoo.exceptions import ValidationError
from odoo.tests import tagged


@tagged("post_install", "-at_install")
class TestCareConnector(AccountTestInvoicingHttpCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.bank = cls.company_data["default_journal_bank"]
        cls.bank.x_care_journal_code = "bank"
        cls.patient = {"name": "Example Patient", "x_care_id": "care-patient", "partner_type": "person"}
        cls.category = {"x_care_id": "care-category", "category_name": "Services"}
        cls.product = {
            "x_care_id": "care-service",
            "product_name": "Consultation",
            "category": cls.category,
            "mrp": "50",
            "taxes": [],
        }
        day = date.today()
        cls.invoice = {
            "x_care_id": "care-invoice",
            "partner_data": cls.patient,
            "invoice_date": day.isoformat(),
            "due_date": day.isoformat(),
            "invoice_items": [
                {"product_data": cls.product, "quantity": "2", "sale_price": "50", "x_care_id": "charge-1"},
            ],
            "care_total": "100",
        }
        cls.payment = {
            "x_care_id": "care-payment",
            "journal_x_care_id": "care-invoice",
            "partner_data": cls.patient,
            "journal_input": "bank",
            "amount": "100",
            "payment_mode": "receive",
            "payment_date": day.isoformat(),
        }
        cls.integration = cls._create_care_user(
            "care-test",
            [
                "care_connector.group_care_integration",
                "base.group_partner_manager",
                "product.group_product_manager",
                "account.group_account_invoice",
            ],
        )
        cls._create_care_user("ordinary", ["account.group_account_invoice"])

    @classmethod
    def _create_care_user(cls, login, groups):
        group_ids = [cls.env.ref(group).id for group in ["base.group_user", *groups]]
        return (
            cls.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": login,
                    "login": login,
                    "password": "integration-test:secret",
                    "company_id": cls.env.company.id,
                    "company_ids": [Command.set(cls.env.company.ids)],
                    "group_ids": [Command.set(group_ids)],
                }
            )
        )

    def _call(self, path, payload, *, login="care-test", secret="integration-test:secret", status=200):
        headers = {"Content-Type": "application/json"}
        if login:
            raw = f"{login}:{secret}".encode()
            headers["Authorization"] = "Basic " + base64.b64encode(raw).decode()
        response = self.url_open(path, data=json.dumps(payload), headers=headers)
        self.assertEqual(response.status_code, status, response.text[:500])
        body = response.json()
        self.assertEqual(body["success"], status == 200)
        return body

    def test_service_identity_required(self):
        self._call("/api/add/partner", self.patient, login=None, status=401)
        self._call("/api/add/partner", self.patient, login="ordinary", status=403)
        self.assertFalse(self.env["res.partner"].search([("x_care_id", "=", "care-patient")]))

    def test_odoo_readonly_keys_cannot_write(self):
        keys = self.env["res.users.apikeys"].with_user(self.integration).sudo()
        readonly = keys._generate("rpc", "Read only", None, readonly=True)
        self._call("/api/add/partner", self.patient, secret=readonly, status=403)
        self.assertFalse(self.env["res.partner"].search([("x_care_id", "=", "care-patient")]))
        writable = keys._generate("rpc", "Read and write", None)
        self._call("/api/add/partner", self.patient, secret=writable)

    def test_validation_does_not_echo_patient_data(self):
        body = self._call("/api/add/partner", {**self.patient, "x_care_id": " "}, status=400)
        self.assertNotIn(self.patient["name"], str(body))

    def test_no_vendor_bills(self):
        self._call("/api/account/move", {**self.invoice, "bill_type": "vendor"}, status=400)

    def test_company_isolation_and_no_country_default(self):
        other = self.env["res.company"].create({"name": "Other facility"})
        unrelated = (
            self.env["res.partner"]
            .sudo()
            .create(
                {
                    "company_id": other.id,
                    "name": "Unrelated",
                    "x_care_id": "care-patient",
                }
            )
        )
        result = self._call("/api/add/partner", self.patient)["partner"]
        self.assertNotEqual(result["id"], unrelated.id)
        partner = self.env["res.partner"].browse(result["id"])
        self.assertEqual(partner.company_id, self.env.company)
        self.assertFalse(partner.country_id)
        self.assertEqual(unrelated.name, "Unrelated")

    def test_shared_legacy_partner_requires_manual_assignment(self):
        partner = self.env["res.partner"].create(
            {"name": "Legacy", "x_care_id": "care-patient", "company_id": False}
        )
        self._call("/api/add/partner", self.patient, status=400)
        self.assertEqual(partner.name, "Legacy")

    def test_service_catalog_idempotency(self):
        self._call("/api/add/category", self.category)
        product = self._call("/api/add/product", self.product)["product"]
        again = self._call("/api/add/product", {**self.product, "mrp": "125"})["product"]
        self.assertEqual(product["id"], again["id"])
        service = self.env["product.product"].browse(product["id"])
        self.assertEqual(service.type, "service")
        self.assertFalse(service.purchase_ok)
        self.assertEqual(service.list_price, 125)

    def test_line_totals_checked_before_rounding_and_on_replay(self):
        line = {**self.invoice["invoice_items"][0], "care_subtotal": "100", "care_line_total": "100"}
        bill = {**self.invoice, "invoice_items": [line]}
        # The rounded gross still matches. Reject either an incorrect subtotal or tax.
        for field in ("care_subtotal", "care_line_total"):
            bad = {**bill, "invoice_items": [{**line, field: "100.04"}]}
            self._call("/api/account/move", bad, status=400)
        created = self._call("/api/account/move", bill)
        self.assertEqual(self._call("/api/account/move", self.invoice), created)
        self._call("/api/account/move", bad, status=400)

    def test_invoice_rollback_on_total_mismatch(self):
        self._call("/api/account/move", {**self.invoice, "care_total": "99.99"}, status=400)
        self.assertFalse(self.env["account.move"].search([("x_care_id", "=", "care-invoice")]))
        self.assertFalse(self.env["res.partner"].search([("x_care_id", "=", "care-patient")]))
        self.assertFalse(self.env["product.template"].search([("x_care_id", "=", "care-service")]))

    def test_invoice_payment_and_replay(self):
        invoice = self._call("/api/account/move", self.invoice)["invoice"]
        self.assertEqual(invoice, self._call("/api/account/move", self.invoice)["invoice"])
        payment = self._call("/api/account/move/payment", self.payment)["payment"]
        self.assertEqual(payment, self._call("/api/account/move/payment", self.payment)["payment"])
        self._call("/api/account/move/payment", {**self.payment, "amount": "99"}, status=400)
        self._call("/api/account/move/return", {"x_care_id": "care-invoice"}, status=400)
        self.assertEqual(self.env["account.move"].browse(invoice["id"]).state, "posted")

    def test_refund_with_applied_discount(self):
        item = self.invoice["invoice_items"][0]
        discount = {
            "discount_type": "amount",
            "rate": 10,
            "disc_amt": -10,
            "discount_group": {"name": "Student", "x_care_id": "student"},
        }
        payload = {
            **self.invoice,
            "care_total": "90",
            "is_refund": True,
            "invoice_items": [{**item, "quantity": -2, "discounts": [discount]}],
        }
        result = self._call("/api/account/move", payload)["invoice"]
        refund = self.env["account.move"].browse(result["id"])
        self.assertEqual(refund.move_type, "out_refund")
        self.assertEqual(refund.amount_total, 90)

    def test_missing_target_never_becomes_advance(self):
        self._call("/api/account/move/payment", self.payment, status=400)
        self._call("/api/account/move/payment", {**self.payment, "journal_x_care_id": " "}, status=400)
        self.assertFalse(self.env["account.payment"].search([("x_care_id", "=", "care-payment")]))

    def test_cannot_pay_another_patient_invoice(self):
        self._call("/api/account/move", self.invoice)
        other = {**self.patient, "x_care_id": "unrelated-patient"}
        self._call("/api/account/move/payment", {**self.payment, "partner_data": other}, status=400)
        self.assertFalse(self.env["account.payment"].search([("x_care_id", "=", "care-payment")]))

    def test_cancel_unpaid_invoice_and_replay(self):
        self._call("/api/account/move", self.invoice)
        payload = {"x_care_id": "care-invoice"}
        cancelled = self._call("/api/account/move/return", payload)["invoice"]
        self.assertEqual(self.env["account.move"].browse(cancelled["id"]).state, "cancel")
        self.assertEqual(cancelled, self._call("/api/account/move/return", payload)["invoice"])

    def test_same_charge_needs_cancellation_before_reissue(self):
        original = self._call("/api/account/move", self.invoice)["invoice"]
        replacement = {**self.invoice, "x_care_id": "replacement"}
        self._call("/api/account/move", replacement, status=400)
        self._call("/api/account/move/return", {"x_care_id": self.invoice["x_care_id"]})
        reissued = self._call("/api/account/move", replacement)["invoice"]
        self.assertNotEqual(original["id"], reissued["id"])

    def test_changed_payload_cannot_overwrite_posted_invoice(self):
        invoice = self._call("/api/account/move", self.invoice)["invoice"]
        self._call("/api/account/move", {**self.invoice, "care_total": "101"}, status=400)
        self.assertEqual(self.env["account.move"].browse(invoice["id"]).amount_total, 100)

    def test_missing_tax_does_not_silently_create_or_drop_it(self):
        payload = {**self.product, "taxes": [{"tax_name": "Unknown CARE tax", "tax_percentage": 1.25}]}
        self._call("/api/add/product", payload, status=400)
        self.assertFalse(self.env["product.template"].search([("x_care_id", "=", "care-service")]))
        self.assertFalse(self.env["account.tax"].search([("name", "=", "Unknown CARE tax")]))

    def test_financial_documents_cannot_repurpose_stock_products(self):
        self.product_a.write({"company_id": self.env.company.id, "x_care_id": "care-service"})
        self._call("/api/add/product", self.product, status=400)
        self.assertEqual(self.product_a.name, "product_a")
        self.assertEqual(self.product_a.standard_price, 800)

    def test_customer_advance_and_cancellation_are_replayable(self):
        advance = dict(self.payment)
        del advance["journal_x_care_id"]
        result = self._call("/api/account/move/payment", advance)["payment"]
        self.assertEqual(result, self._call("/api/account/move/payment", advance)["payment"])
        cancel = {"x_care_id": advance["x_care_id"]}
        cancelled = self._call("/api/account/move/payment/cancel", cancel)["payment"]
        self.assertEqual(cancelled["state"], "canceled")
        self.assertEqual(cancelled, self._call("/api/account/move/payment/cancel", cancel)["payment"])

    def test_payment_cannot_exceed_invoice_balance(self):
        self._call("/api/account/move", self.invoice)
        self._call("/api/account/move/payment", {**self.payment, "amount": "101"}, status=400)
        self.assertFalse(self.env["account.payment"].search([("x_care_id", "=", "care-payment")]))

    def test_payment_precision_preserves_split_tender_and_advances(self):
        self._call("/api/account/move", self.invoice)
        path = "/api/account/move/payment"
        for changes in (
            {"amount": "0.005"},
            {"amount": "100.000001"},
            {"amount": "1.234", "journal_x_care_id": None},
            {"amount": "0.015", "journal_x_care_id": None, "payment_mode": "send"},
        ):
            with self.subTest(changes=changes):
                self._call(path, {**self.payment, **changes}, status=400)
        self.assertFalse(self.env["account.payment"].search([("x_care_id", "=", "care-payment")]))
        for key, amount in (("first", "12.340000"), ("second", "87.66")):
            payload = {**self.payment, "x_care_id": key, "amount": amount}
            receipt = self._call(path, payload)["payment"]
            self.assertEqual(self.env["account.payment"].browse(receipt["id"]).amount, float(amount))
            self.assertEqual(self._call(path, payload)["payment"], receipt)

    def test_manual_receipts_cannot_pay_the_invoice_twice(self):
        self.inbound_payment_method_line.payment_account_id = False
        self._call("/api/account/move", self.invoice)
        self._call("/api/account/move/payment", {**self.payment, "amount": "60"})
        second = {**self.payment, "amount": "41", "x_care_id": "second"}
        self._call("/api/account/move/payment", second, status=400)
        self._call("/api/account/move/payment", {**second, "amount": "40"})

    def test_sale_tax_keeps_fractional_rate(self):
        tax = self.tax_sale_a.copy({"name": "CARE Sales Tax", "amount": 1.25, "amount_type": "percent"})
        payload = {**self.product, "taxes": [{"tax_name": tax.name, "tax_percentage": "1.25"}]}
        result = self._call("/api/add/product", payload)["product"]
        self.assertEqual(self.env["product.product"].browse(result["id"]).taxes_id, tax)

    def test_manual_cashier_link_preserves_login(self):
        self.company_data["default_journal_cash"].x_care_journal_code = "cash"
        cashier = self.env["res.users"].sudo().search([("login", "=", "ordinary")])
        cashier.x_care_id = "cashier"
        self.env["bill.counter"].create(
            {
                "bill_counter": "Reception",
                "x_care_id": "reception",
                "x_care_facility_id": "facility",
            }
        )
        if "cash.session" in self.env:
            self._call(
                "/api/care/cash/session",
                {
                    "external_user_id": "cashier",
                    "external_user_name": "Cashier",
                    "facility_external_id": "facility",
                    "counter_x_care_id": "reception",
                    "opening_balance": 0,
                },
            )
        payload = {
            **self.payment,
            "journal_x_care_id": None,
            "journal_input": "cash",
            "counter_data": {
                "x_care_id": "reception",
                "cashier_id": "cashier",
                "counter_name": "Reception",
                "facility_external_id": "facility",
            },
        }
        result = self._call("/api/account/move/payment", payload)["payment"]
        receipt = self.env["account.payment"].browse(result["id"])
        self.assertEqual(receipt.cashier, cashier)
        self.assertEqual(receipt.cashier.login, "ordinary")
        self.assertEqual(receipt.location.x_care_id, "reception")

    def test_do_not_cancel_reconciled_partial_receipts(self):
        self._call("/api/account/move", self.invoice)
        result = self._call("/api/account/move/payment", {**self.payment, "amount": "60"})["payment"]
        payment = self.env["account.payment"].browse(result["id"])
        self.assertTrue(payment.is_reconciled)
        self._call("/api/account/move/payment/cancel", {"x_care_id": self.payment["x_care_id"]}, status=400)
        self.assertNotEqual(payment.state, "canceled")

    def _billing_payloads(self):
        self.env.company.sudo().care_base_url = "https://care.example.test"
        patient = {**self.patient, "x_care_id": str(uuid4())}
        invoice = {**self.invoice, "partner_data": patient, "x_care_id": str(uuid4())}
        payment = {
            **self.payment,
            "partner_data": patient,
            "x_care_id": str(uuid4()),
            "journal_x_care_id": invoice["x_care_id"],
        }
        links = {"facility_id": str(uuid4()), "account_id": str(uuid4())}
        return invoice, payment, links

    def test_care_links_follow_the_document_company_and_preserve_its_number(self):
        invoice, payment, links = self._billing_payloads()
        result = self._call("/api/account/move", {**invoice, **links, "invoice_number": "OP-003"})["invoice"]
        bill = self.env["account.move"].browse(result["id"])
        receipt_id = self._call("/api/account/move/payment", {**payment, **links})["payment"]["id"]
        receipt = self.env["account.payment"].browse(receipt_id)
        self.assertEqual(bill.care_invoice_number, "OP-003")
        self.assertEqual(bill.name, result["name"])
        self.assertNotEqual(bill.name, bill.care_invoice_number)
        base = f"https://care.example.test/facility/{links['facility_id']}/billing"
        self.assertEqual(bill.care_url, f"{base}/invoices/{invoice['x_care_id']}")
        self.assertEqual(receipt.care_url, f"{base}/payments/{payment['x_care_id']}")
        self.assertEqual(bill.care_account_url, f"{base}/account/{links['account_id']}")
        self.assertEqual(receipt.care_account_url, bill.care_account_url)
        self.assertEqual(
            bill.partner_id.care_url,
            f"https://care.example.test/patient/{invoice['partner_data']['x_care_id']}",
        )
        self.env.company.sudo().care_base_url = False
        self.assertFalse(bill.care_url)
        self.assertFalse(bill.care_account_url)
        self.assertFalse(receipt.care_url)
        self.assertFalse(bill.partner_id.care_url)

    def test_replays_can_only_fill_missing_link_fields(self):
        invoice, payment, links = self._billing_payloads()
        result = self._call("/api/account/move", invoice)["invoice"]
        bill = self.env["account.move"].browse(result["id"])
        self.assertFalse(bill.care_url)
        fingerprint = bill.care_payload_hash
        payload = {**invoice, **links, "invoice_number": "OP-004"}
        item = payload["invoice_items"][0]
        product = {**item["product_data"], "source_revision": 2, "facility_external_id": links["facility_id"]}
        product["category"] = {**product["category"], "source_revision": 3, "retired": False}
        payload["invoice_items"] = [{**item, "product_data": product}]
        self.assertEqual(result, self._call("/api/account/move", payload)["invoice"])
        self.assertEqual(result, self._call("/api/account/move", invoice)["invoice"])
        self.assertEqual(bill.care_payload_hash, fingerprint)
        self.assertEqual(bill.x_care_facility_id, links["facility_id"])
        self.assertEqual(bill.care_invoice_number, "OP-004")
        self._call("/api/account/move", {**payload, "invoice_number": "other"}, status=400)
        self._call("/api/account/move", {**payload, "facility_id": str(uuid4())}, status=400)
        self._call("/api/account/move/payment", {**payment, **links, "account_id": str(uuid4())}, status=400)
        self.assertFalse(self.env["account.payment"].search([("x_care_id", "=", payment["x_care_id"])]))
        receipt = self._call("/api/account/move/payment", payment)["payment"]
        self.assertEqual(receipt, self._call("/api/account/move/payment", {**payment, **links})["payment"])
        self._call("/api/account/move/payment", {**payment, **links, "facility_id": str(uuid4())}, status=400)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            bill.x_care_account_id = str(uuid4())

    def test_billing_link_backfill_requires_confirmed_document_and_patient(self):
        invoice, payment, links = self._billing_payloads()
        bill_id = self._call("/api/account/move", invoice)["invoice"]["id"]
        receipt_id = self._call("/api/account/move/payment", payment)["payment"]["id"]
        bill = self.env["account.move"].browse(bill_id)
        receipt = self.env["account.payment"].browse(receipt_id)
        before = (
            bill.state,
            bill.name,
            bill.amount_total,
            bill.care_payload_hash,
            receipt.state,
            receipt.amount,
        )
        route = "/api/care/billing/link"
        metadata = {
            **links,
            "document_type": "invoice",
            "x_care_id": invoice["x_care_id"],
            "odoo_id": bill.id,
            "patient_id": invoice["partner_data"]["x_care_id"],
            "invoice_number": "OP-005",
        }
        for change in (
            {"odoo_id": bill.id + 1},
            {"patient_id": str(uuid4())},
            {"x_care_id": str(uuid4())},
            {"account_id": "../untrusted"},
            {"amount": 0},
        ):
            self._call(route, {**metadata, **change}, status=400)
        self.assertFalse(bill.care_url)
        self.assertEqual(self._call(route, metadata)["document"], {"id": bill.id})
        self.assertEqual(self._call(route, metadata)["document"], {"id": bill.id})
        self.assertEqual(bill.care_invoice_number, "OP-005")
        self._call(route, {**metadata, "account_id": str(uuid4())}, status=400)
        metadata.update(document_type="payment", x_care_id=payment["x_care_id"], odoo_id=receipt.id)
        self._call(route, metadata, status=400)
        del metadata["invoice_number"]
        self._call(route, {**metadata, "facility_id": str(uuid4())}, status=400)
        self.assertFalse(receipt.care_url)
        self.assertEqual(self._call(route, metadata)["document"], {"id": receipt.id})
        self.assertEqual(receipt.care_account_url, bill.care_account_url)
        self.assertEqual(
            before,
            (bill.state, bill.name, bill.amount_total, bill.care_payload_hash, receipt.state, receipt.amount),
        )

    def test_financial_fingerprints_match_previous_release(self):
        # These hashes were computed by 20.0.2.0.0, before navigation metadata existed.
        day = "2025-04-12"
        bill_id = self._call("/api/account/move", {**self.invoice, "invoice_date": day, "due_date": day})[
            "invoice"
        ]["id"]
        receipt_id = self._call("/api/account/move/payment", {**self.payment, "payment_date": day})[
            "payment"
        ]["id"]
        self.assertEqual(
            self.env["account.move"].browse(bill_id).care_payload_hash,
            "a0ca84ce2babea83f0bc225ecc35d012127bfecf17fb95dc4f6fca5aa67b0013",
        )
        self.assertEqual(
            self.env["account.payment"].browse(receipt_id).care_payload_hash,
            "8eedd0320fd56a30da98205ebb5b0f7d5892e956f2ba9a4b92d316486c3aee7b",
        )

    def test_backfill_rejects_unverified_legacy_invoice(self):
        invoice, _, links = self._billing_payloads()
        patient_id = self._call("/api/add/partner", invoice["partner_data"])["partner"]["id"]
        legacy = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "x_care_id": invoice["x_care_id"],
                "partner_id": patient_id,
            }
        )
        self._call(
            "/api/care/billing/link",
            {
                **links,
                "document_type": "invoice",
                "x_care_id": invoice["x_care_id"],
                "odoo_id": legacy.id,
                "patient_id": invoice["partner_data"]["x_care_id"],
            },
            status=400,
        )
        self.assertFalse(legacy.care_url)
        self.assertFalse(legacy.x_care_account_id)
        self.assertEqual(legacy.state, "draft")
