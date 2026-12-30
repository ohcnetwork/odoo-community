from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from odoo import http
from odoo.addons.care_connector.authentication.authenticate_user import care_endpoint


class Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Movement(Snapshot):
    facility_id: UUID
    location_id: UUID
    product_id: UUID
    dispense_id: UUID
    return_order_id: UUID | None = None
    event_id: str = Field(pattern=r"^[a-f0-9-]{36}:(dispense|cancel|return|cancel_return)$")
    quantity: Decimal = Field(gt=0, max_digits=14, decimal_places=0)

    @model_validator(mode="after")
    def check_event(self):
        source, action = self.event_id.split(":")
        if str(UUID(source)) != source or (
            action in ("dispense", "cancel") and (source != str(self.dispense_id) or self.return_order_id)
        ):
            raise ValueError("Invalid event reference")
        return self


class CareInventory(http.Controller):
    @http.route(
        "/api/care/inventory/snapshot",
        type="http",
        auth="public",
        methods=["POST"],
        csrf=False,
        save_session=False,
    )
    @care_endpoint(Snapshot)
    def snapshot(self, env, data, **kwargs):
        return {"items": env["care.stock.batch"]._snapshot()}

    @http.route(
        "/api/care/inventory/move",
        type="http",
        auth="public",
        methods=["POST"],
        csrf=False,
        save_session=False,
    )
    @care_endpoint(Movement)
    def move(self, env, data, **kwargs):
        event = env["care.stock.event"]._apply(data)
        return {"event_id": event.event_id, "move_id": event.move_id.id}
