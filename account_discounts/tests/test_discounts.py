from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.tests import tagged


@tagged("post_install", "-at_install")
class TestCareDiscounts(AccountTestInvoicingCommon):
    def test_summary_recomputes_using_invoice_currency(self):
        group = self.env["account.discount.group"].create({"name": "Scheme", "x_care_id": "scheme"})
        invoice = self._create_invoice_one_line(
            price_unit=100, quantity=2, discount=10, product_id=self.product_a
        )
        invoice.invoice_line_ids.discount_group_id = group
        self.assertEqual(invoice.discount_summary, f"Scheme: {invoice.currency_id.format(20)}")
        invoice.invoice_line_ids.quantity = 3
        self.assertEqual(invoice.discount_summary, f"Scheme: {invoice.currency_id.format(30)}")
        invoice.invoice_line_ids.discount = 0
        self.assertFalse(invoice.discount_summary)
