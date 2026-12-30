"""Check newly generated patient credits against the original dispense charges."""

from collections import defaultdict
from decimal import Decimal

from care.emr.models.charge_item import ChargeItem
from care.emr.models.invoice import Invoice
from care.emr.models.medication_dispense import MedicationDispense
from care.emr.models.supply_delivery import SupplyDelivery
from care.utils.rounding.rounding import care_round
from rest_framework.exceptions import ValidationError

from care_odoo_community.models import StockMove


def _accumulate(totals, charge, quantity, sign):
    definition = charge.charge_item_definition_id
    if not charge.quantity or charge.quantity <= 0 or charge.total_price is None:
        raise ValidationError("Reconcile the original charge before refunding a patient return")
    totals[definition, "units"] += quantity
    totals[definition, "total"] += sign * charge.total_price * quantity / charge.quantity
    for component in charge.total_price_components or []:
        kind = component["monetary_component_type"]
        code = (component.get("code") or {}).get("code") or ""
        totals[definition, kind, code] += sign * Decimal(str(component["amount"])) * quantity / charge.quantity


def _check_rounded_refunds(credit, original_ids):
    """CARE holds the account lock during credit creation. Count a prior note once, even for split lots."""
    prior = dict(
        SupplyDelivery.objects.filter(
            status="completed",
            order__patient_invoice__account_id=credit.account_id,
            order__patient_invoice__is_refund=True,
            order__patient_invoice__deleted=False,
            order__patient_invoice__status__in=["issued", "balanced"],
        )
        .exclude(order__patient_invoice_id=credit.pk)
        .values_list("external_id", "order__patient_invoice_id")
    )
    sources = defaultdict(set)
    if prior:
        # A single credit may cover two different invoices. Walk only the
        # connected set to avoid using unrelated sales as refund allowance.
        allocations = list(
            StockMove.objects.filter(action=StockMove.Action.RETURN, source_id__in=prior).values_list(
                "source_id", "dispense_id"
            )
        )
        bills = dict(
            MedicationDispense.objects.filter(external_id__in={pk for _, pk in allocations}).values_list(
                "external_id", "charge_item__paid_invoice_id"
            )
        )
        for line, issue in allocations:
            sources[prior[line]].add(bills.get(issue))

    # First check the exact set of sales behind this credit, then include
    # linked mixed-invoice credits and their other sales together.
    linked = set(original_ids)
    while True:
        related = set().union(*(ids for ids in sources.values() if ids & linked))
        if related <= linked:
            break
        linked.update(related)
    totals = dict(
        Invoice.objects.filter(
            pk__in=linked | set(sources),
            account_id=credit.account_id,
            status__in=["issued", "balanced"],
            deleted=False,
        ).values_list("id", "total_gross")
    )
    for group in (original_ids, linked):
        refunds = {key for key, ids in sources.items() if ids <= group}
        if (group | refunds) - totals.keys():
            raise ValidationError("Reconcile the original invoices and return credits")
        returned = abs(credit.total_gross) + sum(abs(totals[pk]) for pk in refunds)
        if returned > sum(totals[pk] for pk in group):
            raise ValidationError("The rounded refund exceeds the original invoice balance. Review partial credits")
        if original_ids == linked:
            break


def check_return_credit(order):
    # CARE builds return charges from today's catalog. Compare them to the
    # actual billed prices and discounts before committing its new credit note.
    credit = order.patient_invoice
    if not credit.is_refund or credit.patient_id != order.patient_id or credit.total_gross > 0:
        raise ValidationError("A patient return requires a credit note for the same patient")
    deliveries = SupplyDelivery.objects.filter(order=order, status="completed").values("external_id")
    allocations = list(
        StockMove.objects.filter(action=StockMove.Action.RETURN, source_id__in=deliveries).values_list(
            "dispense_id", "quantity"
        )
    )
    if not allocations:
        raise ValidationError("No managed return allocations for this credit note")
    originals = (
        MedicationDispense.objects.filter(patient_id=order.patient_id, status="completed")
        .select_related("charge_item__paid_invoice")
        .in_bulk({pk for pk, _ in allocations}, field_name="external_id")
    )
    issued, returned = defaultdict(Decimal), defaultdict(Decimal)
    original_ids = set()
    for pk, quantity in allocations:
        issue = originals.get(pk)
        charge = issue.charge_item if issue else None
        if (
            not charge
            or charge.quantity != issue.quantity
            or charge.patient_id != order.patient_id
            or charge.account_id != credit.account_id
            or not charge.paid_invoice_id
            or charge.paid_invoice.patient_id != credit.patient_id
            or charge.paid_invoice.facility_id != credit.facility_id
            or charge.paid_invoice.account_id != credit.account_id
            or charge.paid_invoice.status not in {"issued", "balanced"}
            or charge.paid_invoice.is_refund
            or charge.paid_invoice.deleted
        ):
            raise ValidationError("Reconcile the original billed dispense and account before issuing a credit note")
        original_ids.add(charge.paid_invoice_id)
        _accumulate(issued, charge, quantity, 1)
    for charge in ChargeItem.objects.filter(paid_invoice=credit):
        _accumulate(returned, charge, charge.quantity, -1)
    if any(care_round(issued[key]) != care_round(returned[key]) for key in issued.keys() | returned.keys()):
        raise ValidationError("Return pricing differs from the original charges. Review the credit with billing")
    _check_rounded_refunds(credit, original_ids)
