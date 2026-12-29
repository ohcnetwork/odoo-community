import { _t } from "@web/core/l10n/translation";

/** Group, icon and colours of each app on the home screen. An app not listed here goes under More, with its own icon. */
export const GROUPS = [
    { id: "finance", name: _t("Finance") },
    { id: "staff", name: _t("Staff") },
    { id: "more", name: _t("More") },
];

export const APPS = {
    "account.menu_finance": { group: "finance", icon: "receipt-text", tone: "green", text: _t("Bills and payments") },
    "care_insurance.menu_insurance_root": { group: "finance", icon: "shield-check", tone: "blue", text: _t("Claims") },
    "payroll.payroll_menu_root": { group: "finance", icon: "banknote", tone: "amber", text: _t("Salaries") },
    "stock.menu_stock_root": { group: "finance", icon: "boxes", tone: "violet", text: _t("Stock") },
    "spreadsheet_dashboard.spreadsheet_dashboard_menu_root": { group: "finance", icon: "layout-dashboard", tone: "sky", text: _t("Reports") },
    "hr.menu_hr_root": { group: "staff", icon: "users", tone: "rose", text: _t("Records") },
    "care_hr_roster.menu_root": { group: "staff", icon: "calendar-clock", tone: "green", text: _t("Shifts") },
    "hr_attendance.menu_hr_attendance_root": { group: "staff", icon: "clock", tone: "orange", text: _t("Clock in and out") },
    "hr_holidays.menu_hr_holidays_root": { group: "staff", icon: "tree-palm", tone: "cyan", text: _t("Leave requests") },
    "hr_recruitment.menu_hr_recruitment_root": { group: "staff", icon: "user-plus", tone: "pink", text: _t("Applicants") },
    "mail.menu_root_discuss": { icon: "messages-square" },
    "calendar.mail_menu_calendar": { icon: "calendar" },
    "contacts.menu_contacts": { icon: "contact-round" },
    "event.event_main_menu": { icon: "graduation-cap" },
    "survey.menu_surveys": { icon: "clipboard-list" },
    "utm.menu_link_tracker_root": { icon: "link" },
    "base.menu_management": { icon: "blocks" },
    "base.menu_administration": { icon: "settings" },
};
