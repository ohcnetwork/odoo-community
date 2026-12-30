from django.http import HttpResponse
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet

from care_odoo_community.connector.connector import OdooConnector
from care_odoo_community.resources.employee.spec import self_service_record
from care_odoo_community.settings import plugin_settings


class EmployeeViewSet(GenericViewSet):
    """Staff can view their own HR record and payslips."""

    permission_classes = [IsAuthenticated]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not plugin_settings.CARE_ODOO_HR_SYNC:
            raise NotFound()

    @action(detail=False, methods=["get"])
    def me(self, request):
        """Department, shifts, training, induction steps, forms and appraisal of the signed-in user."""
        endpoint = f"api/care/hr/self-service?x_care_id={request.user.external_id}"
        employee = OdooConnector.call_api(endpoint, {}, "GET")["employee"]
        return Response(self_service_record(employee))

    @action(detail=False, methods=["get"], url_path=r"me/payslip/(?P<slip_id>\d+)")
    def payslip(self, request, slip_id):
        """The signed-in user's own payslip, as a PDF."""
        endpoint = f"api/care/hr/payslip/{slip_id}?x_care_id={request.user.external_id}"
        response = HttpResponse(OdooConnector.download(endpoint), content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="payslip-{slip_id}.pdf"'
        response["Cache-Control"] = "no-store"
        return response
