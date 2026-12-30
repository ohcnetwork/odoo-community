"""Counter staff exercise CARE's real permissions and writers with Odoo-managed stock."""

from datetime import timedelta
from unittest.mock import patch

from care.emr.models.location import FacilityLocation, FacilityLocationOrganization
from care.emr.models.medication_dispense import MedicationDispense
from care.emr.models.organization import FacilityOrganizationUser
from care.security.models import PermissionModel, RoleModel, RolePermission
from care.security.permissions.medication import MedicationPermissions
from care.security.permissions.supply_delivery import SupplyDeliveryPermissions
from django.urls import reverse
from django.utils import timezone
from model_bakery import baker
from rest_framework.test import APITestCase

from care_odoo_community.connector.connector import OdooConnector
from care_odoo_community.models import OdooStock, OdooStore, StockMove
from care_odoo_community.settings import plugin_settings


class PharmacyAPITests(APITestCase):
    def setUp(self):
        for flag in ("BILLING_SYNC", "HR_SYNC", "INVENTORY_SYNC", "CATALOG_SYNC"):
            self.enterContext(patch.object(plugin_settings, f"CARE_ODOO_{flag}", flag == "INVENTORY_SYNC"))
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

    def dispense(self, quantity=2, **kwargs):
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
        self.assertEqual(self.dispense(5).status_code, 200)
        self.assert_balances(5)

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

    def prescription(self):
        return baker.make(
            "emr.MedicationRequest",
            patient=self.patient,
            encounter=self.encounter,
            requested_product=self.product.product_knowledge,
            status="active",
            do_not_perform=False,
        )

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
        self.assert_balances(10)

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
