import { onMounted, onPatched } from "@odoo/owl";
import { useBus } from "@web/core/utils/hooks";
import { patch } from "@web/core/utils/patch";
import { NavBar } from "@web/webclient/navbar/navbar";
import { WebClient } from "@web/webclient/webclient";

const HOME = "care_theme.action_home";

patch(WebClient.prototype, {
    /** Opens the home screen instead of the first app */
    _loadDefaultApp() {
        return this.actionService.doAction(HOME, { clearBreadcrumbs: true });
    },
});

patch(NavBar.prototype, {
    setup() {
        super.setup();
        const mark = () => this.markCurrentSection();
        useBus(this.env.bus, "ACTION_MANAGER:UI-UPDATED", mark);
        onMounted(mark);
        onPatched(mark);
    },

    openHome() {
        return this.actionService.doAction(HOME, { clearBreadcrumbs: true });
    },

    /** Highlights the menu that holds the open screen. A record opened from a list keeps the list's menu */
    markCurrentSection() {
        const sectionsMenu = this.appSubMenus();
        if (!sectionsMenu) {
            return;
        }
        const action = this.actionService.currentController?.action;
        const holds = (menu) =>
            (action?.id && menu.actionID === action.id) || menu.childrenTree.some(holds);
        const current = this.currentAppSections.find(holds);
        for (const el of sectionsMenu.querySelectorAll("[data-section]")) {
            const entry = el.closest("button") || el;
            entry.classList.toggle("o_care_current", el.dataset.section === String(current?.id));
        }
    },
});
