{
    "name": "Care: Staff",
    "summary": "Keep Odoo employees and departments in line with Care users",
    "description": """
        - Creates an employee for each Care user, with department, role, contact details and date of birth
        - Gives every employee a unique staff number, which can't be edited
        - Holds each person's staff file: registrations and licences with expiry reminders, documents, incidents, family
        - Lets Care read what a staff member may see about themselves (other Care HR add-ons add to it)
    """,
    "version": "20.0.1.0.0",
    "category": "Human Resources",
    "author": "Open Healthcare Network",
    "license": "LGPL-3",
    "depends": ["care_connector", "hr"],
    "data": [
        "data/ir_sequence_data.xml",
        "data/ir_cron_data.xml",
        "views/care_staff_document_views.xml",
        "views/hr_employee_views.xml",
        "security/ir.access.csv",
    ],
    "post_init_hook": "post_init_hook",
    "installable": True,
}
