from types import SimpleNamespace

from odoo.addons.care_connector.pydantic_models.account_move import AccountMoveApiRequest
from odoo.addons.care_connector.pydantic_models.product_product import TaxData
from odoo.addons.care_connector.resources.account_move import AccountUtility
from odoo.addons.l10n_in.tests.common import L10nInTestInvoicingCommon
from odoo.exceptions import ValidationError
from odoo.tests import tagged


def component(code, rate):
    return TaxData(tax_code=code, tax_name=code.upper(), tax_percentage=rate)


@tagged("post_install", "-at_install")
class TestCareIndia(L10nInTestInvoicingCommon):
    def _post_patient_charge(self, state, taxes, *, refund=False):
        # The test chart is registered in Gujarat. Explicitly supply the
        # patient's state so that Odoo can determine the place of supply.
        document_id = "care-credit" if refund else "care-sale"
        data = AccountMoveApiRequest(
            x_care_id=document_id,
            partner_data={
                "name": "Sample Patient",
                "partner_type": "person",
                "x_care_id": "care-patient",
                "country_code": "IN",
                "state": state.code,
            },
            invoice_date=self.test_date,
            due_date=self.test_date,
            is_refund=refund,
            care_total=105 if refund else 210,
            invoice_items=[
                {
                    "x_care_id": f"{document_id}-line",
                    "product_data": {
                        "x_care_id": "care-pharmacy-charge",
                        "product_name": "Sample tablet",
                        "category": {"category_name": "Pharmacy", "x_care_id": "care-pharmacy"},
                        "hsn": "30049099",
                        "taxes": taxes,
                    },
                    "quantity": -1 if refund else 2,
                    "sale_price": 100,
                    "care_subtotal": 100 if refund else 200,
                    "care_line_total": 105 if refund else 210,
                }
            ],
        )
        move = AccountUtility.get_or_create_account_move(self.env, data)
        self.assertEqual(move.state, "posted")
        self.assertEqual(move.move_type, "out_refund" if refund else "out_invoice")
        self.assertEqual(move.l10n_in_state_id, state)
        self.assertEqual(move.amount_untaxed, 100 if refund else 200)
        self.assertEqual(move.amount_tax, 5 if refund else 10)
        self.assertEqual(move.amount_total, data.care_total)
        self.assertEqual(sum(move.line_ids.mapped("balance")), 0)
        return move

    def test_patient_gst_invoice_and_partial_credit(self):
        sale = self._post_patient_charge(self.state_in_gj, [component("gst", 5)])
        credit = self._post_patient_charge(
            self.state_in_gj, [component("cgst", 2.5), component("sgst", 2.5)], refund=True
        )
        self.assertEqual(credit.partner_id, sale.partner_id)
        for move, amount in [(sale, -5), (credit, 2.5)]:
            self.assertEqual(move.invoice_line_ids.tax_ids, self.sgst_sale_5)
            tax_lines = move.line_ids.filtered("tax_line_id")
            self.assertCountEqual(
                [(line.tax_line_id.l10n_in_gst_tax_type, line.balance) for line in tax_lines],
                [("cgst", amount), ("sgst", amount)],
            )

    def test_patient_interstate_igst_invoice(self):
        move = self._post_patient_charge(self.state_in_mh, [component("igst", 5)])
        self.assertEqual(move.invoice_line_ids.tax_ids, self.igst_sale_5)
        tax_line = move.line_ids.filtered("tax_line_id").ensure_one()
        self.assertEqual(tax_line.tax_line_id.l10n_in_gst_tax_type, "igst")
        self.assertEqual(tax_line.balance, -10)

    def test_uses_existing_sale_taxes_by_gst_type_and_decimal_rate(self):
        products = self.env["product.template"]
        self.assertEqual(products._care_sale_taxes([component("igst", 5)]), self.igst_sale_5)
        self.assertEqual(products._care_sale_taxes([component("gst", 5)]), self.sgst_sale_5)
        self.assertEqual(
            products._care_sale_taxes([component("sgst", 2.5), component("cgst", 2.5)]),
            self.sgst_sale_5,
        )

    def test_rejects_inconsistent_tax_components(self):
        for taxes in [
            [component("sgst", 2.5)],
            [component("igst", 5), component("gst", 5)],
            [component("sgst", 2), component("cgst", 3)],
            [component("cgst", 2.5), component("cgst", 2.5)],
            [component("gst", 5.5)],
        ]:
            with self.subTest(taxes=taxes), self.assertRaises(ValidationError):
                self.env["product.template"]._care_sale_taxes(taxes)

    def test_zero_gst_uses_explicit_classification(self):
        company = self.env.company
        products = self.env["product.template"]
        zero = [component("gst", 0)]
        with self.assertRaises(ValidationError):
            products._care_sale_taxes(zero)
        with self.assertRaises(ValidationError):
            company.care_zero_gst_tax_id = self.igst_sale_5
        exempt = self.env["account.chart.template"].ref("exempt_sale")
        company.care_zero_gst_tax_id = exempt
        self.assertEqual(products._care_sale_taxes(zero), exempt)

    def test_hsn_validation_and_company_scope(self):
        products = self.env["product.template"]
        data = SimpleNamespace(hsn="00301234")
        self.assertEqual(products._care_local_values(data), {"l10n_in_hsn_code": "00301234"})
        self.assertEqual(products.with_company(self.outside_in_company)._care_local_values(data), {})
        with self.assertRaises(ValidationError):
            products._care_local_values(SimpleNamespace(hsn="item-42"))

    def test_pan_uses_native_entity_once_and_leaves_vat_alone(self):
        partners = self.env["res.partner"]
        data = SimpleNamespace(pan="abcpm8965e")
        values = partners._care_local_values(data)
        self.assertEqual(values, partners._care_local_values(data))
        self.assertNotIn("vat", values)
        entity = self.env["l10n_in.pan.entity"].browse(values["l10n_in_pan_entity_id"])
        self.assertEqual(entity.name, "ABCPM8965E")
        self.assertEqual(partners.with_company(self.outside_in_company)._care_local_values(data), {})
        with self.assertRaises(ValidationError):
            partners._care_local_values(SimpleNamespace(pan="invalid"))

    def test_upi_setup_is_scoped_and_repeatable(self):
        bank = self.company_data["default_journal_bank"]
        self.env.company._care_configure_upi(bank)
        self.env.company._care_configure_upi(bank)
        self.outside_in_company._care_configure_upi(bank)
        lines = self.env["account.payment.method.line"].search(
            [
                ("company_id", "=", self.env.company.id),
                ("x_care_payment_code", "=", "upi"),
            ]
        )
        self.assertCountEqual(lines.mapped("payment_type"), ["inbound", "outbound"])
        self.assertEqual(lines.journal_id, bank)
