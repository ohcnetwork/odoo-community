from unittest import mock

from care.emr.models.location import FacilityLocation
from care.utils.tests.base import CareAPITestBase


class CountersTests(CareAPITestBase):
    def setUp(self):
        super().setUp()
        from care_odoo_community.settings import plugin_settings

        patch = mock.patch.object(plugin_settings, "CARE_ODOO_CASH_SESSIONS", True)
        patch.start()
        self.addCleanup(patch.stop)

    @mock.patch("care_odoo_community.connector.connector.OdooConnector.call_api")
    def test_only_the_counters_of_the_facility_are_listed(self, call_api):
        user = self.create_super_user()
        here, elsewhere = self.create_facility(user=user), self.create_facility(user=user)
        ours, theirs = (
            FacilityLocation.objects.create(
                name="Counter", facility=facility, form="ro", mode="kind", status="active", operational_status="U"
            )
            for facility in (here, elsewhere)
        )
        counters = [
            {"id": number, "name": "Counter", "x_care_id": str(location.external_id)}
            for number, location in enumerate((ours, theirs), 1)
        ]
        self.client.force_authenticate(user=user)
        call_api.return_value = {"counters": counters}
        answer = self.client.get(f"/api/care_odoo_community/facility/{here.external_id}/cash-session/counters/").json()
        self.assertEqual([counter["x_care_id"] for counter in answer["counters"]], [str(ours.external_id)])
        self.assertEqual(answer["count"], 1)

    @mock.patch("care_odoo_community.connector.connector.OdooConnector.call_api")
    def test_unrelated_user_cannot_manage_cash(self, call_api):
        facility = self.create_facility(user=self.create_super_user())
        self.client.force_authenticate(user=self.create_user())
        for endpoint in ("cash-session/counters/", "cash-session/", "cash-transfer/"):
            response = self.client.get(f"/api/care_odoo_community/facility/{facility.external_id}/{endpoint}")
            self.assertEqual(response.status_code, 403)
        response = self.client.post(f"/api/care_odoo_community/facility/{facility.external_id}/cash-session/", {})
        self.assertEqual(response.status_code, 403)
        call_api.assert_not_called()
