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


def document_identity(env, model, data):
    """A retry must represent the same financial transaction."""
    fingerprint = hashlib.sha256(data.model_dump_json().encode()).hexdigest()
    existing = by_care_id(env, model, data.x_care_id)
    if existing and existing.care_payload_hash != fingerprint:
        raise CareError("A different document already uses this CARE ID. Review it in Odoo.")
    return existing, fingerprint
