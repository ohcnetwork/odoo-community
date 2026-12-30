"""Counter staff exercise CARE's real permissions and writers with Odoo-managed stock."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

from care.emr.models.location import FacilityLocation, FacilityLocationOrganization
from care.emr.models.medication_dispense import MedicationDispense
from care.emr.models.organization import FacilityOrganizationUser
from care.security.models import PermissionModel, RoleModel, RolePermission
from care.security.permissions.medication import MedicationPermissions
from care.security.permissions.supply_delivery import SupplyDeliveryPermissions
from django.db import close_old_connections, connections
from django.urls import reverse
from django.utils import timezone
from model_bakery import baker
from rest_framework.test import APIClient, APITestCase, APITransactionTestCase
from rest_framework_simplejwt.tokens import AccessToken

from care_odoo_community.connector.connector import OdooConnectionError, OdooConnector, OdooError
from care_odoo_community.inventory.tasks import send_stock_moves
from care_odoo_community.models import OdooStock, OdooStore, StockMove
from care_odoo_community.settings import plugin_settings
from care_odoo_community.tests.stock_fakes import FakeReservations


class CounterFixtures:
    def setUp(self):
        for flag in ("BILLING_SYNC", "HR_SYNC", "INVENTORY_SYNC", "CATALOG_SYNC"):
            self.enterContext(patch.object(plugin_settings, f"CARE_ODOO_{flag}", flag == "INVENTORY_SYNC"))
        self.enterContext(patch.object(plugin_settings, "CARE_ODOO_REQUIRE_PRESCRIPTION", True))
        self.enterContext(patch.object(plugin_settings, "CARE_ODOO_SEPARATE_TRANSFER_STAFF", True))
        self.enterContext(patch.object(plugin_settings, "CARE_ODOO_NONPRESCRIPTION_KNOWLEDGE_IDS", ""))
        self.api = self.enterContext(patch.object(OdooConnector, "call_api", side_effect=FakeReservations()))
        self.facility = baker.make("facility.Facility", created_by=baker.make("users.User"))
        self.patient = baker.make("emr.Patient")
        self.encounter = baker.make("emr.Encounter", patient=self.patient, facility=self.facility)
        knowledge = baker.make(
            "emr.ProductKnowledge",
            facility=self.facility,
            status="active",
            name="Oral rehydration salts",
            slug=f"f-{self.facility.external_id}-salts",
            product_type="medication",
            base_unit={"system": "http://unitsofmeasure.org", "code": "{sachet}", "display": "Sachet"},
        )
        self.product = baker.make(
            "emr.Product",
            facility=self.facility,
            product_knowledge=knowledge,
            product_type="medication",
            status="active",
            standard_pack_size=10,
            batch={"lot_number": "A1"},
            expiration_date=timezone.now() + timedelta(days=30),
        )
        self.second_product = baker.make(
            "emr.Product",
            facility=self.facility,
            product_knowledge=knowledge,
            product_type="medication",
            status="active",
            standard_pack_size=10,
            batch={"lot_number": "A2"},
            expiration_date=timezone.now() + timedelta(days=60),
        )
        self.org = baker.make("emr.FacilityOrganization", facility=self.facility)
        self.other_org = baker.make("emr.FacilityOrganization", facility=self.facility)
        self.counter, self.item = self.store(self.org, 1)
        self.other, self.other_item = self.store(self.other_org, 2)
        self.dispenser = self.staff(MedicationPermissions.write_medication_dispense)
        self.client.force_authenticate(user=self.dispenser)

    def store(self, org, number):
        store = baker.make(FacilityLocation, facility=self.facility, status="active", inventory_usage="store")
        baker.make(FacilityLocationOrganization, location=store, organization=org)
        item = baker.make("emr.InventoryItem", location=store, product=self.product, status="active", net_content=10)
        if number == 1:
            self.second_lot = baker.make(
                "emr.InventoryItem", location=store, product=self.second_product, status="active", net_content=8
            )
            OdooStock.objects.create(item=self.second_lot, synced_at=timezone.now())
        OdooStore.objects.create(location=store, odoo_location_id=number)
        OdooStock.objects.create(item=item, synced_at=timezone.now())
        return store, item

    def staff(self, *permissions, org=None):
        user = baker.make("users.User", is_superuser=False)
        role = baker.make(RoleModel)
        for permission in permissions:
            model, _ = PermissionModel.objects.get_or_create(slug=permission.name)
            RolePermission.objects.create(role=role, permission=model)
        FacilityOrganizationUser.objects.create(user=user, role=role, organization=org or self.org)
        return user

    def prescription(self):
        return baker.make(
            "emr.MedicationRequest",
            patient=self.patient,
            encounter=self.encounter,
            requested_product=self.product.product_knowledge,
            status="active",
            do_not_perform=False,
        )


class PharmacyAPITests(CounterFixtures, APITestCase):
    def dispense(self, quantity=2, **kwargs):
        if "authorizing_request" not in kwargs:
            kwargs["authorizing_request"] = str(self.prescription().external_id)
        payload = {
            "status": "completed",
            "encounter": str(self.encounter.external_id),
            "location": str(self.counter.external_id),
            "item": str(self.item.external_id),
            "quantity": quantity,
            **kwargs,
        }
        return self.client.post(reverse("medication-dispense-list"), payload, format="json")

    def assert_balances(self, own, other=10):
        self.item.refresh_from_db()
        self.other_item.refresh_from_db()
        self.assertEqual((self.item.net_content, self.other_item.net_content), (own, other))

    def update_dispense(self, dispense_id, status, **kwargs):
        url = reverse("medication-dispense-detail", kwargs={"external_id": dispense_id})
        return self.client.put(url, {"status": status, **kwargs}, format="json")

    def start_return(self, quantity, *, patient=None, location=None):
        order = baker.make(
            "emr.DeliveryOrder",
            patient=patient or self.patient,
            destination=location or self.counter,
            status="in_progress",
        )
        return self.client.post(
            reverse("supply_delivery-list"),
            {
                "status": "in_progress",
                "order": str(order.external_id),
                "supplied_item": str(self.product.external_id),
                "supplied_item_quantity": quantity,
                "supplied_item_condition": "normal",
            },
            format="json",
        )

    def receive_return(self, response, *, condition="normal"):
        self.assertEqual(response.status_code, 200, response.data)
        url = reverse("supply_delivery-detail", kwargs={"external_id": response.data["id"]})
        return self.client.put(url, {"status": "completed", "supplied_item_condition": condition}, format="json")

    def test_location_permissions_and_stock_are_independent_checks(self):
        response = self.dispense(location=str(self.other.external_id), item=str(self.other_item.external_id))
        self.assertEqual(response.status_code, 403, response.data)
        response = self.dispense(item=str(self.other_item.external_id))
        self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(StockMove.objects.exists())
        response = self.dispense()
        self.assertEqual(response.status_code, 200, response.data)
        self.assert_balances(8)
        self.assertEqual(StockMove.objects.get().stock_id, self.item.pk)

    def test_wrong_patient_order(self):
        order = baker.make(
            "emr.DispenseOrder",
            facility=self.facility,
            patient=baker.make("emr.Patient"),
            location=self.counter,
            status="in_progress",
        )
        response = self.dispense(order=str(order.external_id))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(StockMove.objects.exists())
        self.assert_balances(10)

    def test_read_only_and_other_store_cannot_change_a_dispense(self):
        response = self.dispense()
        self.assertEqual(response.status_code, 200, response.data)
        dispense_id = response.data["id"]
        reader = self.staff(MedicationPermissions.read_medication_dispense)
        self.client.force_authenticate(user=reader)
        self.assertEqual(self.dispense().status_code, 403)
        self.assertEqual(self.update_dispense(dispense_id, "cancelled").status_code, 403)
        self.client.force_authenticate(
            user=self.staff(MedicationPermissions.write_medication_dispense, org=self.other_org)
        )
        self.assertEqual(self.update_dispense(dispense_id, "cancelled").status_code, 403)
        self.assert_balances(8)
        self.assertEqual(StockMove.objects.count(), 1)

    def test_dispenser_and_returns_staff_have_separate_location_permissions(self):
        response = self.dispense()
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.start_return(1).status_code, 403)
        self.client.force_authenticate(user=self.staff(SupplyDeliveryPermissions.can_write_medication_return))
        self.assertEqual(self.dispense().status_code, 403)
        self.assertEqual(self.start_return(1, location=self.other).status_code, 403)
        wrong_patient = self.start_return(1, patient=baker.make("emr.Patient"))
        response = self.receive_return(wrong_patient)
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("outstanding dispenses", str(response.data))
        self.assert_balances(8)
        self.assertEqual(StockMove.objects.count(), 1)

    def test_split_returns_respect_loose_units_and_pending_credits(self):
        first = self.dispense(2)
        second = self.dispense(3)
        self.assertEqual(first.status_code, 200, first.data)
        self.assertEqual(second.status_code, 200, second.data)
        self.assert_balances(5)
        self.client.force_authenticate(user=self.staff(SupplyDeliveryPermissions.can_write_medication_return))
        draft = self.start_return(3)
        self.assert_balances(5)
        self.assertEqual(self.receive_return(draft, condition="damaged").status_code, 400)
        response = self.receive_return(draft)
        self.assertEqual(response.status_code, 200, response.data)
        self.assert_balances(8)
        self.assertEqual(self.receive_return(self.start_return(3)).status_code, 400)
        self.assertEqual(self.receive_return(self.start_return(2)).status_code, 200)
        credits = StockMove.objects.filter(action="return").order_by("id")
        self.assertEqual(
            [(str(move.dispense_id), move.quantity) for move in credits],
            [(first.data["id"], 2), (second.data["id"], 1), (second.data["id"], 2)],
        )
        self.client.force_authenticate(user=self.dispenser)
        self.assertEqual(self.update_dispense(first.data["id"], "cancelled").status_code, 400)
        self.assertEqual(self.dispense(6).status_code, 400)
        self.api.side_effect.available = "0"
        last = self.dispense(5, status="preparation")
        self.assertEqual(last.status_code, 200, last.data)
        self.assert_balances(5)
        self.assertEqual(self.dispense(1).status_code, 400)
        self.assertEqual(self.update_dispense(last.data["id"], "completed").status_code, 200)
        self.assert_balances(5)

    def test_reservation_failure_shows_staff_guidance_instead_of_upstream_diagnostics(self):
        for failure in (
            OdooConnectionError("Odoo unavailable"),
            OdooError("Odoo rejected internal location 123", http_status=409),
            {"message": "private reservation data"},
        ):
            with self.subTest(failure=failure):
                self.api.side_effect = [failure]
                response = self.dispense(status="preparation")
                self.assertEqual(response.status_code, 400, response.data)
                self.assertIn("Could not reserve this batch", response.data["errors"][0]["msg"])
                self.assertNotIn("odoo", str(response.data).lower())
                self.assertNotIn("internal location", str(response.data))
                self.assertNotIn("private reservation data", str(response.data))
                self.assertFalse(MedicationDispense.objects.exists())
                self.assertFalse(StockMove.objects.exists())
                self.assert_balances(10)

    def test_failed_handover_keeps_the_hold_and_allows_cancellation(self):
        prepared = self.dispense(status="preparation")
        self.assertEqual(prepared.status_code, 200, prepared.data)
        dispense_id = prepared.data["id"]
        self.api.side_effect = OdooError("Odoo rejected internal reservation 123")
        response = self.update_dispense(dispense_id, "completed")
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("Do not hand over", response.data["errors"][0]["msg"])
        self.assertNotIn("odoo", str(response.data).lower())
        self.assertEqual(MedicationDispense.objects.get().status, "preparation")
        self.assertEqual(StockMove.objects.get().action, "hold_dispense")
        self.assert_balances(8)
        self.assertEqual(self.update_dispense(dispense_id, "cancelled").status_code, 200)
        self.assertEqual(StockMove.objects.get().action, "release_dispense")
        self.assert_balances(8)

    def test_handover_reduces_free_balance_after_an_external_withdrawal(self):
        preparation = self.dispense(3, status="preparation")
        self.assertEqual(preparation.status_code, 200, preparation.data)
        self.assert_balances(7)
        self.api.side_effect.available = "1"
        self.assertEqual(self.update_dispense(preparation.data["id"], "completed").status_code, 200)
        self.assert_balances(1)

    def test_dispense_can_only_join_an_order_for_the_same_counter_and_patient(self):
        response = self.dispense()
        self.assertEqual(response.status_code, 200, response.data)
        dispense_id = response.data["id"]
        order = baker.make(
            "emr.DispenseOrder", facility=self.facility, patient=self.patient, location=self.other, status="in_progress"
        )
        response = self.update_dispense(dispense_id, "completed", order=str(order.external_id))
        self.assertEqual(response.status_code, 400)
        self.assertIsNone(MedicationDispense.objects.get().order_id)
        authorized = baker.make(
            "emr.DispenseOrder",
            facility=self.facility,
            patient=self.patient,
            location=self.counter,
            status="in_progress",
        )
        response = self.update_dispense(dispense_id, "completed", order=str(authorized.external_id))
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(MedicationDispense.objects.get().order_id, authorized.id)
        self.assertEqual(StockMove.objects.count(), 1)
        self.assert_balances(8)

    def test_withdrawn_and_do_not_perform_requests_never_issue_stock(self):
        request = self.prescription()
        for status in (
            "draft",
            "on_hold",
            "stopped",
            "cancelled",
            "entered_in_error",
            "ended",
            "completed",
            "unknown",
            "active",
        ):
            with self.subTest(status=status):
                request.status = status
                request.do_not_perform = status == "active"
                request.save()
                response = self.dispense(authorizing_request=str(request.external_id))
                self.assertEqual(response.status_code, 400, response.data)
        self.assert_balances(10)
        self.assertFalse(StockMove.objects.exists())

    def test_different_product_requires_recorded_substitution(self):
        request = self.prescription()
        request.requested_product = baker.make(
            "emr.ProductKnowledge",
            facility=self.facility,
            status="active",
            product_type="medication",
            name="Prescribed product",
            slug=f"f-{self.facility.external_id}-prescribed",
            base_unit=self.product.product_knowledge.base_unit,
        )
        request.save()
        payload = {"authorizing_request": str(request.external_id), "status": "preparation"}
        self.assertEqual(self.dispense(**payload).status_code, 400)
        substitution = {"was_substituted": False, "substitution_type": "G", "reason": "OS"}
        self.assertEqual(self.dispense(**payload, substitution=substitution).status_code, 400)
        self.assert_balances(10)
        substitution["was_substituted"] = True
        response = self.dispense(**payload, substitution=substitution)
        self.assertEqual(response.status_code, 200, response.data)
        dispense_id = response.data["id"]
        response = self.update_dispense(dispense_id, "completed")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(MedicationDispense.objects.get().substitution, substitution)
        self.assertEqual(StockMove.objects.count(), 1)
        self.assert_balances(8)

    def test_stop_after_preparation_blocks_handover_but_allows_cancellation(self):
        request = self.prescription()
        response = self.dispense(status="preparation", authorizing_request=str(request.external_id))
        self.assertEqual(response.status_code, 200, response.data)
        dispense_id = response.data["id"]
        request.status = "stopped"
        request.save()
        self.assertEqual(self.update_dispense(dispense_id, "completed").status_code, 400)
        self.assertEqual(MedicationDispense.objects.get().status, "preparation")
        self.assert_balances(8)
        self.assertEqual(self.update_dispense(dispense_id, "cancelled").status_code, 200)
        self.assert_balances(8)
        self.assertEqual(StockMove.objects.get().action, "release_dispense")

    def test_removal_after_preparation_blocks_handover(self):
        response = self.dispense(10, status="preparation")
        self.assertEqual(response.status_code, 200, response.data)
        dispense_id = response.data["id"]
        OdooStock.objects.filter(pk=self.item.pk).update(removal_date=timezone.now())
        self.assertEqual(self.update_dispense(dispense_id, "completed").status_code, 400)
        OdooStock.objects.filter(pk=self.item.pk).update(removal_date=None)
        self.assertEqual(self.update_dispense(dispense_id, "completed").status_code, 200)
        self.assert_balances(0)
        self.assertEqual(StockMove.objects.count(), 1)

    def test_partial_dispensing_updates_the_matching_prescription_only(self):
        request = self.prescription()
        payload = {"authorizing_request": str(request.external_id), "fully_dispensed": False}
        other = baker.make("emr.Encounter", facility=self.facility, patient=baker.make("emr.Patient"))
        response = self.dispense(encounter=str(other.external_id), **payload)
        self.assertEqual(response.status_code, 404, response.data)
        self.assertFalse(StockMove.objects.exists())
        response = self.dispense(2, **payload)
        self.assertEqual(response.status_code, 200, response.data)
        request.refresh_from_db()
        self.assertEqual(request.dispense_status, "partial")
        payload["fully_dispensed"] = True
        response = self.dispense(3, **payload)
        self.assertEqual(response.status_code, 200, response.data)
        request.refresh_from_db()
        self.assertEqual(request.dispense_status, "complete")
        self.assertEqual(list(StockMove.objects.order_by("pk").values_list("quantity", flat=True)), [2, 3])
        self.assert_balances(5)

    def test_only_authorized_transfer_dispatch_reserves_counter_stock(self):
        order = baker.make("emr.DeliveryOrder", origin=self.counter, destination=self.other, status="draft")
        payload = {
            "status": "in_progress",
            "order": str(order.external_id),
            "supplied_inventory_item": str(self.item.external_id),
            "supplied_item_quantity": 8,
            "supplied_item_condition": "normal",
        }

        def reserve(endpoint, data):
            self.assertEqual(endpoint, "api/care/inventory/reserve")
            self.assertEqual(data["location_id"], str(self.counter.external_id))
            self.assertEqual(data["destination_id"], str(self.other.external_id))
            return {"event_id": data["event_id"], "move_id": 57, "state": "assigned", "available": "2"}

        url = reverse("supply_delivery-list")
        with patch.object(OdooConnector, "call_api", side_effect=reserve) as api:
            self.assertEqual(self.client.post(url, payload, format="json").status_code, 403)
            api.assert_not_called()
            self.client.force_authenticate(user=self.staff(SupplyDeliveryPermissions.can_write_supply_delivery))
            response = self.client.post(url, payload, format="json")
            self.assertEqual(response.status_code, 200, response.data)
            api.assert_called_once()
        self.assert_balances(2)
        self.client.force_authenticate(user=self.dispenser)
        self.assertEqual(self.dispense(3).status_code, 400)
        self.assertEqual(self.dispense(2).status_code, 200)
        self.assert_balances(0)
        self.assertEqual(
            list(StockMove.objects.order_by("pk").values_list("action", flat=True)), ["reserve", "dispense"]
        )

    def test_medication_requires_an_active_request_except_approved_nonprescription_products(self):
        approved = str(self.product.product_knowledge.external_id)
        with patch.object(plugin_settings, "CARE_ODOO_NONPRESCRIPTION_KNOWLEDGE_IDS", str(self.product.external_id)):
            response = self.dispense(authorizing_request=None)
            self.assertEqual(response.status_code, 400, response.data)
            self.assertIn("active prescription", str(response.data))
        self.api.assert_not_called()
        self.assert_balances(10)
        with patch.object(plugin_settings, "CARE_ODOO_NONPRESCRIPTION_KNOWLEDGE_IDS", approved):
            self.assertEqual(self.dispense(authorizing_request=None).status_code, 200)
        self.assert_balances(8)

    def test_replaying_an_order_for_a_partial_or_nonprescription_issue_does_not_reserve_twice(self):
        approved = str(self.product.product_knowledge.external_id)
        with patch.object(plugin_settings, "CARE_ODOO_NONPRESCRIPTION_KNOWLEDGE_IDS", approved):
            for request_id, key in ((str(self.prescription().external_id), "partial"), (None, "otc")):
                payload = {
                    "status": "preparation",
                    "authorizing_request": request_id,
                    "create_dispense_order": {"alternate_identifier": key},
                    "fully_dispensed": False,
                }
                result = self.dispense(**payload)
                self.assertEqual(result.status_code, 200, result.data)
                again = self.dispense(**payload)
                self.assertEqual(again.status_code, 400, again.data)
                self.assertIn("already includes this batch", str(again.data))
                payload["create_dispense_order"] = {"alternate_identifier": f"{key}-retry"}
                retry = self.dispense(**payload)
                self.assertEqual(retry.status_code, 400, retry.data)
                self.assertIn("already being prepared", retry.data["errors"][0]["msg"])
        self.assertEqual(self.api.call_count, 2)
        self.assert_balances(6)

    def test_new_order_can_complete_a_handed_over_partial(self):
        request = str(self.prescription().external_id)
        first = self.dispense(
            status="preparation",
            authorizing_request=request,
            create_dispense_order={"alternate_identifier": "first"},
            fully_dispensed=False,
        )
        self.assertEqual(first.status_code, 200, first.data)
        self.assertEqual(self.update_dispense(first.data["id"], "completed").status_code, 200)
        remainder = self.dispense(
            status="preparation",
            authorizing_request=request,
            create_dispense_order={"alternate_identifier": "remainder"},
            fully_dispensed=True,
        )
        self.assertEqual(remainder.status_code, 200, remainder.data)
        self.assert_balances(6)

    def test_consumable_without_a_prescription_still_reserves_units(self):
        # A facility with a non-medication batch instead of the medication fixture.
        type(self.product).objects.filter(pk=self.product.pk).update(product_type="consumable")
        knowledge = self.product.product_knowledge
        type(knowledge).objects.filter(pk=knowledge.pk).update(product_type="consumable")
        response = self.dispense(authorizing_request=None)
        self.assertEqual(response.status_code, 200, response.data)
        self.assert_balances(8)
        self.assertIsNotNone(StockMove.objects.get().reserved_move_id)

    def test_coded_request_requires_matching_system_and_code(self):
        knowledge = self.product.product_knowledge
        knowledge.code = {"system": "https://example.org/drugs", "code": "ORS", "display": "Salts"}
        knowledge.save(update_fields=["code"])
        request = self.prescription()
        request.requested_product = None
        request.medication = {**knowledge.code, "system": "https://example.org/other"}
        request.save()
        payload = {"authorizing_request": str(request.external_id)}
        self.assertEqual(self.dispense(**payload).status_code, 400)
        request.medication = knowledge.code
        request.save()
        self.assertEqual(self.dispense(**payload).status_code, 200)
        self.assert_balances(8)

    def test_closed_fill_cannot_be_reopened_or_reissued_from_a_second_counter(self):
        request = self.prescription()
        payload = {"authorizing_request": str(request.external_id)}
        response = self.dispense(**payload)
        self.assertEqual(response.status_code, 200, response.data)
        dispense_id = response.data["id"]
        request.refresh_from_db()
        self.assertEqual(request.dispense_status, "complete")
        self.assertEqual(self.update_dispense(dispense_id, "completed", fully_dispensed=False).status_code, 400)
        self.assertEqual(self.update_dispense(dispense_id, "preparation").status_code, 400)
        self.client.force_authenticate(
            user=self.staff(MedicationPermissions.write_medication_dispense, org=self.other_org)
        )
        response = self.dispense(
            location=str(self.other.external_id),
            item=str(self.other_item.external_id),
            fully_dispensed=False,
            **payload,
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("fully dispensed", str(response.data))
        self.assert_balances(8)
        self.assertEqual(StockMove.objects.count(), 1)

    def test_split_preparations_can_be_handed_over_after_closing_the_parent_prescription(self):
        request = self.prescription()
        parent = baker.make(
            "emr.MedicationRequestPrescription", patient=self.patient, encounter=self.encounter, status="active"
        )
        request.prescription = parent
        request.save()
        payload = {
            "status": "preparation",
            "when_prepared": timezone.now().isoformat(),
            "fully_dispensed": True,
            "create_dispense_order": {"alternate_identifier": "counter-batch-1"},
            "authorizing_request": str(request.external_id),
        }
        first = self.dispense(**payload)
        self.assertEqual(first.status_code, 200, first.data)
        self.assertEqual(self.dispense(**payload).status_code, 400)
        second = self.dispense(3, item=str(self.second_lot.external_id), **payload)
        self.assertEqual(second.status_code, 200, second.data)
        self.assertEqual(first.data["order"]["id"], second.data["order"]["id"])
        self.assertEqual(StockMove.objects.filter(action="hold_dispense").count(), 2)
        parent.status = "completed"
        parent.save()
        for line in [first, second]:
            response = self.update_dispense(line.data["id"], "completed")
            self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(StockMove.objects.filter(action="dispense").count(), 2)
        self.assert_balances(8)
        self.second_lot.refresh_from_db()
        self.assertEqual(self.second_lot.net_content, 5)

    def test_dispatch_and_receipt_need_their_own_store_permissions_and_distinct_staff(self):
        order = baker.make("emr.DeliveryOrder", origin=self.counter, destination=self.other, status="draft")
        permission = SupplyDeliveryPermissions.can_write_supply_delivery
        dispatcher = self.staff(permission)
        second_dispatcher = self.staff(permission)
        receiver = self.staff(permission, org=self.other_org)
        payload = {
            "status": "in_progress",
            "order": str(order.external_id),
            "supplied_inventory_item": str(self.item.external_id),
            "supplied_item_quantity": 2,
            "supplied_item_condition": "normal",
        }
        url = reverse("supply_delivery-list")
        self.client.force_authenticate(user=receiver)
        self.assertEqual(self.client.post(url, payload, format="json").status_code, 403)
        self.api.assert_not_called()
        self.client.force_authenticate(user=dispatcher)
        response = self.client.post(url, payload, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        line = reverse("supply_delivery-detail", kwargs={"external_id": response.data["id"]})
        receive = {"status": "completed", "supplied_item_condition": "normal"}
        self.client.force_authenticate(user=second_dispatcher)
        self.assertEqual(self.client.put(line, receive, format="json").status_code, 403)
        self.assertEqual(self.client.post(url, payload, format="json").status_code, 200)
        # Even a staff member authorized at both stores cannot confirm their own order.
        role = FacilityOrganizationUser.objects.get(user=second_dispatcher).role
        FacilityOrganizationUser.objects.create(user=second_dispatcher, role=role, organization=self.other_org)
        response = self.client.put(line, receive, format="json")
        self.assertEqual(response.status_code, 403, response.data)
        self.assertIn("different member", str(response.data))
        self.assertEqual(StockMove.objects.filter(action="reserve").count(), 2)
        self.client.force_authenticate(user=receiver)
        response = self.client.put(line, receive, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(StockMove.objects.filter(action="transfer").count(), 1)
        self.assert_balances(6)

    def test_preparation_cannot_be_handed_over_without_fresh_stock_or_live_prescription(self):
        parent = baker.make(
            "emr.MedicationRequestPrescription", patient=self.patient, encounter=self.encounter, status="on_hold"
        )
        request = self.prescription()
        request.prescription = parent
        request.save()
        payload = {"status": "preparation", "authorizing_request": str(request.external_id)}
        self.assertEqual(self.dispense(**payload).status_code, 400)
        parent.status = "active"
        parent.save()
        prepared = self.dispense(**payload)
        self.assertEqual(prepared.status_code, 200, prepared.data)
        dispense_id = prepared.data["id"]
        for stale in (None, timezone.now() - timedelta(days=1)):
            OdooStock.objects.filter(pk=self.item.pk).update(synced_at=stale)
            self.assertEqual(self.update_dispense(dispense_id, "completed").status_code, 400)
        OdooStock.objects.filter(pk=self.item.pk).update(synced_at=timezone.now())
        parent.status = "stopped"
        parent.save()
        self.assertEqual(self.update_dispense(dispense_id, "completed").status_code, 400)
        self.assertEqual(StockMove.objects.get().action, "hold_dispense")
        self.assertEqual(self.update_dispense(dispense_id, "cancelled").status_code, 200)
        self.assertEqual(StockMove.objects.get().action, "release_dispense")
        self.api.assert_called_once()
        self.assert_balances(8)

    def test_replacing_a_cancelled_preparation_under_its_closed_parent_requires_same_order(self):
        parent = baker.make(
            "emr.MedicationRequestPrescription", patient=self.patient, encounter=self.encounter, status="active"
        )
        request = self.prescription()
        request.prescription = parent
        request.save()
        payload = {"status": "preparation", "authorizing_request": str(request.external_id), "fully_dispensed": True}
        first = self.dispense(**payload, create_dispense_order={"alternate_identifier": "replacement"})
        self.assertEqual(first.status_code, 200, first.data)
        parent.status = "completed"
        parent.save()
        self.assertEqual(self.update_dispense(first.data["id"], "cancelled").status_code, 200)
        self.assertEqual(self.dispense(**payload).status_code, 400)
        replacement = self.dispense(**payload, order=first.data["order"]["id"], item=str(self.second_lot.external_id))
        self.assertEqual(replacement.status_code, 200, replacement.data)
        self.assertEqual(
            list(StockMove.objects.order_by("pk").values_list("action", flat=True)),
            ["release_dispense", "hold_dispense"],
        )

    def test_cancelling_a_partial_line_cannot_reopen_a_remaining_final_fill(self):
        request = self.prescription()
        payload = {
            "authorizing_request": str(request.external_id),
            "create_dispense_order": {"alternate_identifier": "partial"},
        }
        partial = self.dispense(1, **payload, fully_dispensed=False)
        self.assertEqual(partial.status_code, 200, partial.data)
        self.assertEqual(self.dispense(2, **payload, fully_dispensed=True).status_code, 200)
        self.assertEqual(self.update_dispense(partial.data["id"], "cancelled").status_code, 200)
        self.assertEqual(self.dispense(1, **payload, fully_dispensed=True).status_code, 400)
        self.assertEqual(StockMove.objects.filter(action="dispense").count(), 2)


class PharmacyConcurrencyTests(CounterFixtures, APITransactionTestCase):
    def test_standard_checkout_accepts_split_lots_only_within_one_batch_request(self):
        # The standard pharmacy client sets the same timestamp and final flag on
        # every lot. Use real batch transactions so a retry gets a new transaction.
        when_prepared = timezone.now().isoformat()

        def checkout(request, *items):
            requests = [
                {
                    "url": reverse("medication-dispense-list"),
                    "method": "POST",
                    "reference_id": f"dispense_lot_{item.external_id}",
                    "body": {
                        "status": "preparation",
                        "when_prepared": when_prepared,
                        "encounter": str(self.encounter.external_id),
                        "location": str(self.counter.external_id),
                        "authorizing_request": str(request.external_id),
                        "item": str(item.external_id),
                        "quantity": "1",
                        "fully_dispensed": True,
                        "create_dispense_order": {"alternate_identifier": str(request.external_id)},
                    },
                }
                for item in items
            ]
            return self.client.post(
                reverse("batch-requests-list"),
                {"requests": requests},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(self.dispenser)}",
            )

        request = self.prescription()
        first = checkout(request, self.item)
        self.assertEqual(first.status_code, 200, first.data)
        later = checkout(request, self.second_lot)
        self.assertEqual(later.status_code, 400, later.data)
        self.assertIn("fully dispensed", str(later.data))
        self.api.assert_called_once()

        split = checkout(self.prescription(), self.item, self.second_lot)
        self.assertEqual(split.status_code, 200, split.data)
        lines = split.data["results"]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["data"]["order"]["id"], lines[1]["data"]["order"]["id"])
        self.assertEqual(StockMove.objects.filter(action="hold_dispense").count(), 3)
        self.item.refresh_from_db()
        self.second_lot.refresh_from_db()
        self.assertEqual((self.item.net_content, self.second_lot.net_content), (8, 7))

    def test_two_counters_racing_for_the_same_request_only_reserve_once(self):
        request = self.prescription()
        second = self.staff(MedicationPermissions.write_medication_dispense, org=self.other_org)
        start = Barrier(2, timeout=30)

        def issue(user, item):
            close_old_connections()
            try:
                client = APIClient()
                client.force_authenticate(user=user)
                payload = {
                    "status": "completed",
                    "encounter": str(self.encounter.external_id),
                    "location": str(item.location.external_id),
                    "item": str(item.external_id),
                    "quantity": 1,
                    "fully_dispensed": True,
                    "authorizing_request": str(request.external_id),
                }
                start.wait()
                return client.post(reverse("medication-dispense-list"), payload, format="json")
            finally:
                connections["default"].close()

        with patch.object(send_stock_moves, "delay"), ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(issue, self.dispenser, self.item)
            other = executor.submit(issue, second, self.other_item)
            responses = sorted([first.result(), other.result()], key=lambda response: response.status_code)
        self.assertEqual([r.status_code for r in responses], [200, 400])
        self.assertIn("fully dispensed", str(responses[1].data))
        self.assertEqual(StockMove.objects.count(), 1)
        self.api.assert_called_once()
        self.item.refresh_from_db()
        self.other_item.refresh_from_db()
        self.assertEqual(self.item.net_content + self.other_item.net_content, 19)
