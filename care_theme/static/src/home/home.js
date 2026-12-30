import { Component, onMounted, onWillUnmount } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { APPS, GROUPS } from "./apps";

export class Home extends Component {
    static template = "care_theme.Home";

    setup() {
        this.menus = useService("menu");
        this.command = useService("command");
        this.company = user.activeCompany.name;
        // The top bar shows the logo here, and no app's menus
        onMounted(() => document.body.classList.add("o_care_home_open"));
        onWillUnmount(() => document.body.classList.remove("o_care_home_open"));
    }

    get greeting() {
        const hour = new Date().getHours();
        if (hour < 12) {
            return _t("Good morning, %s", user.name);
        }
        return hour < 17 ? _t("Good afternoon, %s", user.name) : _t("Good evening, %s", user.name);
    }

    get groups() {
        const order = Object.keys(APPS);
        const rank = ({ menu }) => (menu.xmlid in APPS ? order.indexOf(menu.xmlid) : order.length);
        const apps = this.menus
            .getApps()
            .map((menu) => ({ menu, group: "more", ...APPS[menu.xmlid] }))
            .sort((a, b) => rank(a) - rank(b));
        return GROUPS.map((group) => ({
            ...group,
            apps: apps.filter((app) => app.group === group.id),
        })).filter((group) => group.apps.length);
    }

    iconStyle(app) {
        return `--care-icon: url("/care_theme/static/src/home/icons/${app.icon || "blocks"}.svg")`;
    }

    href(menu) {
        return `/odoo/${menu.actionPath || "action-" + menu.actionID}`;
    }

    search() {
        this.command.openMainPalette({ searchValue: "/" });
    }
}

registry.category("actions").add("care_theme.home", Home);
