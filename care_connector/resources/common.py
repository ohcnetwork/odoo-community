import hashlib

from ..authentication.authenticate_user import CareError


def by_care_id(env, model, external_id):
    """Never match a blank ID, another company, or an unscoped legacy record."""
    if not external_id:
        raise CareError("A CARE ID is required")
    result = (
        env[model]
        .with_context(active_test=False)
        .search(
            [
                ("company_id", "in", [False, env.company.id]),
                ("x_care_id", "=", external_id),
            ],
            limit=2,
        )
    )
    if result and (len(result) != 1 or result.company_id != env.company):
        raise CareError("Resolve shared or duplicate CARE IDs before importing")
    return result


# Preserve the original financial fingerprint, including nulls and defaults.
# Navigation metadata and catalog revisions do not change a posted charge.
_CATALOG_CONTEXT = {"facility_external_id": True, "slug": True, "source_revision": True}
_NAVIGATION_FIELDS = {
    "facility_id": True,
    "account_id": True,
    "invoice_number": True,
    "invoice_items": {
        "__all__": {
            # These assertions are checked against the native line on every
            # request, including replays of documents posted by older versions.
            "care_subtotal": True,
            "care_line_total": True,
            "product_data": {
                **_CATALOG_CONTEXT,
                "category": {**_CATALOG_CONTEXT, "retired": True},
            }
        }
    },
}


def document_identity(env, model, data):
    """A retry must represent the same financial transaction."""
    payload = data.model_dump_json(exclude=_NAVIGATION_FIELDS)
    fingerprint = hashlib.sha256(payload.encode()).hexdigest()
    existing = by_care_id(env, model, data.x_care_id)
    if existing and existing.care_payload_hash != fingerprint:
        raise CareError("A different document already uses this CARE ID. Review it in Odoo.")
    return existing, fingerprint


def document_link_values(data):
    if data.account_id and not data.facility_id:
        raise CareError("A CARE billing account needs a facility")
    values = {}
    if data.facility_id:
        values["x_care_facility_id"] = str(data.facility_id)
    if data.account_id:
        values["x_care_account_id"] = str(data.account_id)
    if number := getattr(data, "invoice_number", None):
        values["care_invoice_number"] = number
    return values


def check_billing_context(document, values):
    for field in ("x_care_facility_id", "x_care_account_id"):
        if field in values and document[field] and values[field] != document[field]:
            raise CareError("The CARE facility or billing account differs from the linked document")
    if document._name == "account.payment" and document.location and "x_care_facility_id" in values:
        if document.location.x_care_facility_id != values["x_care_facility_id"]:
            raise CareError("The CARE facility differs from the payment counter")


def enrich_document(document, patient_id, values):
    """Fill missing link fields only, without re-posting or altering financial terms."""
    if not values:
        return
    if (
        not document.care_payload_hash
        or document.partner_id.x_care_id != str(patient_id)
        or document.partner_id.company_id != document.company_id
    ):
        raise CareError("The imported document and patient do not match")

    if document._name == "account.move":
        if document.move_type not in {"out_invoice", "out_refund"}:
            raise CareError("An imported customer invoice or credit note is required")
        related = document.matched_payment_ids
    else:
        if document.partner_type != "customer" or "care_invoice_number" in values:
            raise CareError("Invalid payment link")
        related = document.invoice_ids

    check_billing_context(document, values)
    if any(document[key] and document[key] != value for key, value in values.items()):
        raise CareError("The existing CARE document reference differs")

    missing = {key: value for key, value in values.items() if not document[key]}
    if not missing:
        return
    # Serialize simultaneous backfills of both sides of a payment.
    related = related.filtered("care_payload_hash")
    if not document.try_lock_for_update() or len(related.try_lock_for_update()) != len(related):
        raise CareError("Another transaction is changing this document. Retry later.")
    for linked in related:
        check_billing_context(linked, values)
    document.write(missing)


def link_existing_document(env, data):
    model = "account.move" if data.document_type == "invoice" else "account.payment"
    document = by_care_id(env, model, str(data.x_care_id))
    if not document or document.id != data.odoo_id:
        raise CareError("No matching CARE document was imported in this company")
    enrich_document(document, data.patient_id, document_link_values(data))
    return document
