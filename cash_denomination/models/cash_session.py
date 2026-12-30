import math

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError


class CashSession(models.Model):
    _name = "cash.session"
    _description = "Cash Session"
    _order = "opened_at desc"

    # === IDENTITY (from CARE) ===
    external_user_id = fields.Char(
        string="User ID",
        required=True,
        index=True,
        help="External user identifier from CARE",
    )
    external_user_name = fields.Char(string="User Name", required=True, help="Display name from CARE")

    # === LOCATION ===
    counter_id = fields.Many2one("bill.counter", string="Counter", required=True, index=True)

    company_id = fields.Many2one(related="counter_id.company_id", store=True, index=True)
    currency_id = fields.Many2one(related="company_id.currency_id")
    balance_revision = fields.Integer(default=0, readonly=True, copy=False)
    _open_session_unique = models.UniqueIndex(
        "(external_user_id, counter_id) WHERE status = 'open'",
        "This cashier already has an open session at this counter.",
    )

    # === LIFECYCLE ===
    status = fields.Selection(
        [
            ("open", "Open"),
            ("closed", "Closed"),
        ],
        string="Status",
        default="open",
        required=True,
        index=True,
    )
    opened_at = fields.Datetime(string="Opened At", default=fields.Datetime.now, required=True)
    closed_at = fields.Datetime(string="Closed At")

    # === BALANCE ===
    opening_balance = fields.Monetary(string="Opening Balance", default=0.0)
    expected_amount = fields.Monetary(string="Expected Amount", compute="_compute_expected", store=False)

    # === CLOSING SNAPSHOT (frozen on close) ===
    closing_expected = fields.Monetary(string="Closing Expected", readonly=True)
    # Legacy read fields only. A closing snapshot does not imply a physical count.
    closing_declared = fields.Monetary(string="Closing Declared", readonly=True)
    closing_difference = fields.Monetary(string="Closing Difference", readonly=True)

    # === CLOSED BY (CARE identity) ===
    closed_by_ext_id = fields.Char(string="Closed By ID")
    closed_by_name = fields.Char(string="Closed By Name")

    # === BALANCE REVIEW ===
    difference_status = fields.Selection(
        [
            ("none", "No Review Requested"),
            ("open", "Open"),
            ("reviewed", "Reviewed"),
        ],
        string="Review Status",
        default="none",
    )
    difference_note = fields.Text(string="Resolution Note")

    # === RELATIONS ===
    payment_ids = fields.One2many("account.payment", "cash_session_id", string="Payments")
    outgoing_transfer_ids = fields.One2many("cash.transfer", "from_session_id", string="Outgoing Transfers")
    incoming_transfer_ids = fields.One2many("cash.transfer", "to_session_id", string="Incoming Transfers")

    # === COMPUTED FIELDS ===
    payment_count = fields.Integer(string="Payment Count", compute="_compute_payment_count")
    pending_outgoing_count = fields.Integer(string="Pending Outgoing", compute="_compute_pending_counts")
    pending_incoming_count = fields.Integer(string="Pending Incoming", compute="_compute_pending_counts")
    pending_outgoing_amount = fields.Monetary(
        string="Pending Outgoing Amount",
        compute="_compute_pending_amounts",
        help="Total amount reserved in pending outgoing transfers",
    )
    available_balance = fields.Monetary(
        string="Available Balance",
        compute="_compute_available_balance",
        help="Balance available for new transfers (expected - pending outgoing)",
    )

    # === DISPLAY NAME ===
    display_name = fields.Char(compute="_compute_display_name", store=True)

    def write(self, values):
        # A manager may document the review, never edit the balance or the cashier.
        if values.keys() - {"difference_status", "difference_note"} or any(
            session.status != "closed" or session.difference_status == "none" for session in self
        ):
            raise ValidationError(self.env._("Only the review of a closed cash session can be changed."))
        return super().write(values)

    @api.constrains("opening_balance")
    def _check_opening_balance(self):
        for session in self:
            if not math.isfinite(session.opening_balance) or session.opening_balance < 0:
                raise UserError(self.env._("Opening balance must be a non-negative amount."))

    def _lock_for_balance_change(self):
        """Write a common row so concurrent cash changes cannot use stale balances."""
        self.check_access("write")
        if len(self.try_lock_for_update()) != len(self):
            raise UserError(self.env._("A cash session is busy. Try again."))
        for session in self:
            if session.status != "open":
                raise UserError(self.env._("The cash session must be open."))
            super(CashSession, session).write({"balance_revision": session.balance_revision + 1})
        self.flush_recordset(["balance_revision"])

    @api.depends("external_user_name", "counter_id.bill_counter", "opened_at")
    def _compute_display_name(self):
        for session in self:
            counter_name = session.counter_id.bill_counter if session.counter_id else "Unknown"
            date_str = session.opened_at.strftime("%Y-%m-%d %H:%M") if session.opened_at else ""
            session.display_name = f"{session.external_user_name} @ {counter_name} ({date_str})"

    @api.depends("payment_ids")
    def _compute_payment_count(self):
        for session in self:
            session.payment_count = len(session.payment_ids)

    @api.depends("outgoing_transfer_ids.status", "incoming_transfer_ids.status")
    def _compute_pending_counts(self):
        for session in self:
            session.pending_outgoing_count = len(
                session.outgoing_transfer_ids.filtered(lambda t: t.status == "pending")
            )
            session.pending_incoming_count = len(
                session.incoming_transfer_ids.filtered(lambda t: t.status == "pending")
            )

    @api.depends(
        "outgoing_transfer_ids",
        "outgoing_transfer_ids.amount",
        "outgoing_transfer_ids.status",
    )
    def _compute_pending_amounts(self):
        for session in self:
            pending_transfers = session.outgoing_transfer_ids.filtered(lambda t: t.status == "pending")
            session.pending_outgoing_amount = sum(pending_transfers.mapped("amount"))

    @api.depends("expected_amount", "pending_outgoing_amount")
    def _compute_available_balance(self):
        """Available balance = expected - pending outgoing (reserved funds)."""
        for session in self:
            session.available_balance = session.expected_amount - session.pending_outgoing_amount

    @api.depends(
        "opening_balance",
        "status",
        "closing_expected",
        "balance_revision",
        "payment_ids",
        "payment_ids.amount",
        "payment_ids.payment_type",
        "payment_ids.journal_id",
        "payment_ids.state",
        "outgoing_transfer_ids",
        "outgoing_transfer_ids.amount",
        "outgoing_transfer_ids.status",
        "incoming_transfer_ids",
        "incoming_transfer_ids.amount",
        "incoming_transfer_ids.status",
    )
    def _compute_expected(self):
        for session in self:
            if session.status == "closed":
                session.expected_amount = session.closing_expected
                continue
            expected = session.opening_balance

            # + Cash payments received (inbound), excluding cancelled payments
            for payment in session.payment_ids:
                if payment.journal_id.type == "cash" and payment.state in {"paid", "reconciled"}:
                    if payment.payment_type == "inbound":
                        expected += payment.amount
                    elif payment.payment_type == "outbound":
                        expected -= payment.amount

            # + Accepted incoming transfers
            for transfer in session.incoming_transfer_ids:
                if transfer.status == "accepted":
                    expected += transfer.amount

            # - Accepted outgoing transfers
            for transfer in session.outgoing_transfer_ids:
                if transfer.status == "accepted":
                    expected -= transfer.amount

            session.expected_amount = expected

    @api.private
    def action_close(self, closed_by_ext_id, closed_by_name):
        self.ensure_one()
        if self.external_user_id != closed_by_ext_id:
            raise UserError(self.env._("Only the cashier can close this session."))
        self._lock_for_balance_change()
        if self.pending_outgoing_count or self.pending_incoming_count:
            raise UserError(self.env._("Resolve all pending handovers before closing the session."))

        expected = self.expected_amount
        requires_review = not self.counter_id.is_main_cash and not self.currency_id.is_zero(expected)
        super().write(
            {
                "status": "closed",
                "closed_at": fields.Datetime.now(),
                "closing_expected": expected,
                "closed_by_ext_id": closed_by_ext_id,
                "closed_by_name": closed_by_name,
                "difference_status": "open" if requires_review else "none",
            }
        )
        return True

    def action_view_outgoing_transfers(self):
        """View outgoing transfers for this session."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": "Outgoing Transfers",
            "res_model": "cash.transfer",
            "view_mode": "list,form",
            "domain": [("from_session_id", "=", self.id)],
            "context": {"default_from_session_id": self.id},
        }

    def action_view_incoming_transfers(self):
        """View incoming transfers for this session."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": "Incoming Transfers",
            "res_model": "cash.transfer",
            "view_mode": "list,form",
            "domain": [("to_session_id", "=", self.id)],
            "context": {"default_to_session_id": self.id},
        }
