"""Read-only Odoo shell checks immediately after the successful CARE live cashier test."""

from decimal import Decimal
from uuid import UUID


def money(value):
    return Decimal(str(value)).quantize(Decimal("0.01"))


def check(env):
    if env.cr.dbname != "livestock":
        raise ValueError("Use the disposable livestock test database")
    moves = env["account.move"]
    invoice = moves.search(
        [
            ("company_id", "=", env.company.id),
            ("move_type", "=", "out_invoice"),
            ("x_care_id", "!=", False),
            ("state", "=", "posted"),
        ],
        order="id desc",
        limit=1,
    ).ensure_one()
    bills = moves.search(
        [
            ("company_id", "=", env.company.id),
            ("x_care_account_id", "=", invoice.x_care_account_id),
            ("move_type", "in", ["out_invoice", "out_refund"]),
        ],
        order="id",
    )
    assert len(bills) == 3 and bills[0] == invoice
    assert len(set(bills.mapped("x_care_id"))) == 3
    expected = [
        ("out_invoice", 4, 9, [("bank", 6), ("cash", 3)]),
        ("out_refund", 1, 2, [("cash", 2)]),
        ("out_refund", 3, 7, [("cash", 7)]),
    ]
    charges = set()
    postings = bills
    for bill, (kind, units, total, tenders) in zip(bills, expected, strict=True):
        assert bill.move_type == kind and bill.state == "posted"
        assert bill.partner_id == invoice.partner_id
        assert bill.x_care_facility_id == invoice.x_care_facility_id
        assert bill.payment_state == "paid" and not bill.amount_residual
        assert money(bill.amount_total) == total
        sign = -1 if kind == "out_invoice" else 1
        line = bill.invoice_line_ids.filtered(
            lambda row: row.display_type == "product"
        ).ensure_one()
        charges.add(UUID(line.x_care_id))
        assert line.product_id.product_tmpl_id.x_care_id
        assert (line.quantity, line.price_unit, line.discount) == (units, 2.5, 20)
        assert money(line.price_subtotal) == 2 * units
        assert money(line.price_total) == Decimal("2.20") * units
        assert money(line.balance) == sign * units * 2
        tax = bill.line_ids.filtered("tax_line_id").ensure_one()
        assert tax.tax_line_id.name == "CARE fixture sales tax"
        assert money(tax.balance) == sign * Decimal("0.20") * units
        rounding = bill.line_ids.filtered(
            lambda row: row.display_type == "rounding"
        ).ensure_one()
        assert money(rounding.balance) == sign * (total - money(line.price_total))
        payments = bill.reconciled_payment_ids
        assert sorted((p.journal_id.type, money(p.amount)) for p in payments) == tenders
        for payment in payments:
            assert payment.payment_type == ("inbound" if sign < 0 else "outbound")
            assert payment.is_reconciled and payment.state == "reconciled"
            assert (
                payment.x_care_id
                and payment.x_care_account_id == bill.x_care_account_id
            )
            assert payment.x_care_facility_id == bill.x_care_facility_id
            assert payment.partner_id == bill.partner_id
            postings |= payment.move_id
        print(
            kind,
            units,
            "units",
            "total",
            total,
            "tax",
            money(bill.amount_tax),
            "residual",
            bill.amount_residual,
        )
    assert len(charges) == 3 and len(postings) == 7
    for move in postings:
        assert move.state == "posted"
        assert money(sum(move.line_ids.mapped("debit"))) == money(
            sum(move.line_ids.mapped("credit"))
        )
    for accounts in (["asset_receivable"], ["income", "expense"], ["asset_current"]):
        lines = postings.line_ids.filtered(
            lambda line: line.account_id.account_type in accounts
        )
        assert lines and money(sum(lines.mapped("balance"))) == 0
    print(
        "Verified 3 posted charges, 4 reconciled payments, 7 balanced moves and zero net receivable"
    )


check(env)  # noqa: F821
