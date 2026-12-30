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
    dispense_id: UUID | None = None
    destination_id: UUID | None = None
    order_id: UUID | None = None
    return_order_id: UUID | None = None
    event_id: str = Field(
        pattern=r"^[a-f0-9-]{36}:(dispense|cancel|return|cancel_return|transfer|cancel_transfer)$"
    )
    quantity: Decimal = Field(gt=0, max_digits=14, decimal_places=0)

    @model_validator(mode="after")
    def check_event(self):
        source, action = self.event_id.split(":")
        if str(UUID(source)) != source:
            raise ValueError("Invalid event source")
        if action in ("transfer", "cancel_transfer"):
            if (
                not self.destination_id
                or self.destination_id == self.location_id
                or not self.order_id
                or self.dispense_id
                or self.return_order_id
            ):
                raise ValueError("Invalid transfer")
            return self
        if (
            not self.dispense_id
            or self.destination_id
            or self.order_id
            or (
                action in ("dispense", "cancel") and (source != str(self.dispense_id) or self.return_order_id)
            )
        ):
            raise ValueError("Invalid event reference")
        return self


class Transfer(Movement):
    event_id: str = Field(pattern=r"^[a-f0-9-]{36}:transfer$")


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
        return {
            "items": env["care.stock.batch"]._snapshot(),
            "reservations": env["care.stock.event"]._reservations(),
        }

    @http.route(
        "/api/care/inventory/reserve",
        type="http",
        auth="public",
        methods=["POST"],
        csrf=False,
        save_session=False,
    )
    @care_endpoint(Transfer, group="stock.group_stock_user")
    def reserve(self, env, data, **kwargs):
        event = env["care.stock.event"]._reserve(data)
        return event._reservation_response()

    @http.route(
        "/api/care/inventory/release",
        type="http",
        auth="public",
        methods=["POST"],
        csrf=False,
        save_session=False,
    )
    @care_endpoint(Transfer, group="stock.group_stock_user")
    def release(self, env, data, **kwargs):
        event = env["care.stock.event"]._release(data)
        return event._reservation_response()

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


class Store(Snapshot):
    location_id: UUID
    facility_id: UUID
    name: str = Field(min_length=1, max_length=512)


class Stores(Snapshot):
    items: list[Store] = Field(min_length=1, max_length=100)


class CareStores(http.Controller):
    @http.route(
        "/api/care/inventory/stores",
        type="http",
        auth="public",
        methods=["POST"],
        csrf=False,
        save_session=False,
    )
    @care_endpoint(Stores, group="stock.group_stock_user")
    def ensure_stores(self, env, data, **kwargs):
        return {"items": env["care.stock.location"]._ensure_stores(data.items)}
