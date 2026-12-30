from datetime import date

from pydantic import BaseModel, TypeAdapter


class DepartmentData(BaseModel):
    x_care_id: str
    name: str
    parent: "DepartmentData | None" = None


class EmployeeData(BaseModel):
    x_care_id: str
    name: str
    email: str | None = None
    phone: str | None = None
    gender: str | None = None
    birthday: date | None = None
    job_title: str | None = None
    departments: list[DepartmentData] = []
    roles: list[str] = []
    retired: bool = False
    # They already work here, so Odoo doesn't start an induction
    existing: bool = False


# Expose only staff-facing fields. Optional HR sections retain their original
# shape and stay absent if the corresponding service is not configured.
_employee = TypeAdapter(dict)
_self_service_fields = {
    "staff_number": True,
    "name": True,
    "department": True,
    "job_title": True,
    "manager": True,
    "steps": {"__all__": {"id", "process", "name", "due_on", "instructions"}},
    "trainings": {"__all__": {"id", "name", "start", "end", "trainer", "mode"}},
    "forms": {"__all__": {"title", "url"}},
    "appraisal": {"period_end", "score"},
    "shifts": {"__all__": {"id", "date", "name", "code", "start", "end", "department", "note"}},
    "announcements": {"__all__": {"id", "title", "body", "published_on"}},
    "payslips": {"__all__": {"id", "number", "date_from", "date_to", "gross", "net"}},
}


def self_service_record(employee: dict) -> dict:
    return _employee.dump_python(employee, mode="json", include=_self_service_fields)
