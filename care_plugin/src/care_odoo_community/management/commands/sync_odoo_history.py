"""Controlled initial billing import and metadata-only repair for existing exports."""

from contextlib import nullcontext
from datetime import date
from uuid import UUID

from care.emr.models.invoice import Invoice
from care.emr.models.payment_reconciliation import PaymentReconciliation
from care.facility.models import Facility
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Exists, OuterRef, Subquery
from pydantic import ValidationError

from care_odoo_community.billing import Operation, queue_document
from care_odoo_community.connector.connector import OdooConnector, OdooError
from care_odoo_community.models import BillingEvent
from care_odoo_community.resources.account_move.invoice import build_invoice_payload
from care_odoo_community.resources.account_move_payment.payment import build_payment_payload
from care_odoo_community.settings import plugin_settings


def link_document(source, operation, apply):
    if source.original_account != source.account.external_id:
        raise CommandError("An exported document has changed billing accounts. Review the original export.")
    if not apply:
        return
    data = {
        "document_type": operation.value,
        "odoo_id": source.remote_id,
        "x_care_id": str(source.external_id),
        "patient_id": str(source.account.patient.external_id),
        "facility_id": str(source.facility.external_id),
        "account_id": str(source.account.external_id),
    }
    if operation == Operation.INVOICE and (number := (source.number or "").strip()):
        data["invoice_number"] = number
    response = OdooConnector.call_api("api/care/billing/link", data)
    doc = response.get("document")
    if not isinstance(doc, dict) or type(doc.get("id")) is not int or doc["id"] != source.remote_id:
        raise CommandError("Unexpected Odoo document acknowledgement. Check the target database.")


class Command(BaseCommand):
    help = "Preview a facility's missing billing exports or restore links to previously acknowledged documents"

    def add_arguments(self, parser):
        parser.add_argument("mode", choices=("billing", "links"))
        parser.add_argument("--facility", required=True, type=UUID, help="CARE facility UUID")
        parser.add_argument("--start", type=date.fromisoformat, help="First creation date (YYYY-MM-DD)")
        parser.add_argument("--end", type=date.fromisoformat, help="Last creation date (inclusive)")
        parser.add_argument("--apply", action="store_true", help="Queue missing exports or send link metadata")

    def handle(self, mode, facility, start, end, apply, **options):
        billing = mode == "billing"
        if billing and not plugin_settings.CARE_ODOO_BILLING_SYNC:
            raise CommandError("Enable CARE_ODOO_BILLING_SYNC first")
        if (billing or start or end) and not (start and end and start <= end):
            raise CommandError("Supply both --start and --end in chronological order")
        if not Facility.objects.filter(external_id=facility).exists():
            raise CommandError("Unknown CARE facility")
        scope = {"facility__external_id": facility}
        if start:
            scope["created_date__date__range"] = (start, end)
        invoices = Invoice.objects.filter(**scope).select_related("patient")
        payments = PaymentReconciliation.objects.filter(**scope).select_related("target_invoice")
        if billing:
            invoices = invoices.filter(status__in=("issued", "balanced"))
            payments = payments.filter(status="active", issuer_type="patient", outcome="complete").exclude(
                reconciliation_type="adjustment"
            )
        counts = {}
        # No network traffic inside the transaction. Periodic delivery starts after commit.
        with transaction.atomic() if billing and apply else nullcontext():
            for operation, sources, builder in (
                (Operation.INVOICE, invoices, build_invoice_payload),
                (Operation.PAYMENT, payments, build_payment_payload),
            ):
                events = BillingEvent.objects.filter(operation=operation, document_id=OuterRef("external_id"))
                if billing:
                    sources = sources.filter(~Exists(events))
                    if apply:
                        sources = sources.select_for_update(of=("self",))
                else:
                    events = events.filter(sent_at__isnull=False, odoo_id__isnull=False)
                    sources = sources.filter(Exists(events)).annotate(
                        remote_id=Subquery(events.values("odoo_id")),
                        original_account=Subquery(events.values("account_id")),
                    )
                count = 0
                for source in (
                    sources.select_related("facility", "account__patient").order_by("pk").iterator(chunk_size=200)
                ):
                    if source.account.facility_id != source.facility_id or (
                        operation == Operation.INVOICE and source.patient_id != source.account.patient_id
                    ):
                        raise CommandError("A document does not match its billing account")
                    try:
                        if not billing:
                            link_document(source, operation, apply)
                        else:
                            if operation == Operation.PAYMENT:
                                self.check_payment(source, invoices)
                            if apply:
                                if not queue_document(source, operation, builder, dispatch=False):
                                    continue
                            else:
                                builder(source)
                    except (OdooError, ValidationError) as exc:
                        raise CommandError(
                            f"Could not process {operation.value} {source.external_id}. Review the Odoo mapping."
                        ) from exc
                    count += 1
                counts[operation] = count
        action = ("Queued" if billing else "Linked") if apply else "Preview only"
        self.stdout.write(f"{action} — {counts[Operation.INVOICE]} invoices, {counts[Operation.PAYMENT]} payments")

    def check_payment(self, payment, invoices):
        if payment.method == "cash" and plugin_settings.CARE_ODOO_CASH_SESSIONS:
            raise CommandError("Historical cash payments cannot be attributed to a current cash session")
        target = payment.target_invoice
        if target and (
            target.deleted or target.status not in ("issued", "balanced") or target.is_refund != payment.is_credit_note
        ):
            raise CommandError("Issue the matching invoice first and check the payment direction")
        if (
            target
            and not invoices.filter(pk=target.pk).exists()
            and not BillingEvent.objects.filter(
                operation=Operation.INVOICE, document_id=target.external_id, account_id=payment.account.external_id
            ).exists()
        ):
            raise CommandError("Import the payment's invoice first or include it in this date range")
