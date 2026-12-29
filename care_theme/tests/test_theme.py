from odoo.tests import HttpCase, tagged


@tagged("post_install", "-at_install")
class TestTheme(HttpCase):
    def test_sign_in_page(self):
        page = self.url_open("/web/login").text
        self.assertIn("Staff sign-in", page)
        self.assertIn("o_care_login_strip", page)
        self.assertIn('name="password"', page)

    def test_reset_page(self):
        self.env["ir.config_parameter"].set_bool("auth_signup.reset_password", True)
        page = self.url_open("/web/reset_password").text
        self.assertIn("Reset password", page)
        self.assertIn('name="login"', page)

    def test_home_opens_first(self):
        """Signing in lands on the home screen, and an app opens from it"""
        self.browser_js(
            "/odoo",
            """
            (async () => {
                const find = async (selector) => {
                    for (let i = 0; i < 100; i++) {
                        const el = document.querySelector(selector);
                        if (el) return el;
                        await new Promise((done) => setTimeout(done, 100));
                    }
                    throw new Error("Not found: " + selector);
                };
                (await find(".o_care_home a[data-menu-xmlid='base.menu_administration']")).click();
                await find(".o_menu_sections .o_care_current");
                (await find(".o_navbar_apps_menu button")).click();
                await find(".o_care_home");
                console.log("test successful");
            })().catch((error) => console.error(error.message));
            """,
            login="admin",
        )
