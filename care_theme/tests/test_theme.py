from lxml import html

from odoo.tests import HttpCase, tagged


@tagged("post_install", "-at_install")
class TestTheme(HttpCase):
    def _page(self, url):
        response = self.url_open(url)
        self.assertEqual(response.status_code, 200)
        page = html.fromstring(response.content)
        if page.xpath("//div[contains(@class,'oe_website_login_container')]"):
            # Odoo Website supplies a different login frame for its public pages.
            self.assertFalse(page.xpath("//p[@class='o_care_login_hint']"))
        else:
            self.assertTrue(page.xpath("//img[@class='o_care_login_logo' and @alt='CARE']"))
            self.assertTrue(page.xpath("//div[@class='o_care_login_strip']"))
        return page

    def test_native_login_controls(self):
        page = self._page("/web/login?redirect=/odoo")
        if page.xpath("//img[@class='o_care_login_logo']"):
            self.assertTrue(page.xpath("//h1[@class='o_care_login_title']"))
        self.assertTrue(page.xpath("//owl-component[@name='web.user_switch']"))
        [form] = page.xpath("//form[@action='/web/login' and @method='post' and @data-captcha='login']")
        self.assertTrue(form.xpath(".//input[@name='csrf_token' and @value]"))
        self.assertTrue(form.xpath(".//input[@name='login' and @autocomplete='username']"))
        self.assertTrue(form.xpath(".//input[@name='password' and @autocomplete='current-password']"))
        self.assertTrue(form.xpath(".//button[contains(@class,'o_show_password') and @aria-label]"))
        self.assertTrue(form.xpath(".//button[@type='submit']"))
        self.assertTrue(form.xpath(".//input[@name='redirect' and @value='/odoo']"))
        self.assertTrue(form.xpath(".//input[@name='type' and @value='password']"))
        if self.env.ref("auth_passkey.auth_passkey_login", raise_if_not_found=False):
            self.assertTrue(form.xpath(".//input[@name='webauthn_response']"))
            self.assertTrue(form.xpath(".//a[contains(@class,'passkey_login_link')]"))

    def test_signup_and_recovery_follow_odoo_configuration(self):
        if not self.env.ref("auth_signup.login", raise_if_not_found=False):
            page = self._page("/web/login")
            self.assertFalse(page.xpath("//a[starts-with(@href,'/web/reset_password')]"))
            return
        settings = self.env["ir.config_parameter"].sudo()
        settings.set_bool("auth_signup.reset_password", True)
        settings.set_str("auth_signup.invitation_scope", "b2c")
        page = self._page("/web/login")
        self.assertTrue(page.xpath("//a[starts-with(@href,'/web/reset_password')]"))
        self.assertTrue(page.xpath("//a[starts-with(@href,'/web/signup')]"))
        reset = self._page("/web/reset_password")
        self.assertTrue(reset.xpath("//form[@data-captcha='password_reset']//input[@name='login']"))
        signup = self._page("/web/signup")
        self.assertTrue(signup.xpath("//form[@data-captcha='signup']//input[@name='confirm_password']"))
        settings.set_bool("auth_signup.reset_password", False)
        settings.set_str("auth_signup.invitation_scope", "b2b")
        page = self._page("/web/login")
        self.assertFalse(page.xpath("//a[starts-with(@href,'/web/reset_password')]"))
        self.assertFalse(page.xpath("//a[starts-with(@href,'/web/signup')]"))

    def test_frontend_and_backend_assets(self):
        qweb = self.env["ir.qweb"]
        for bundle_name, marker in (
            ("web.assets_frontend", b".o_care_login"),
            ("web.assets_web", b".o_care_home"),
        ):
            bundle = qweb._get_asset_bundle(bundle_name, css=True, js=False)
            css = bytes(bundle.css().raw)
            self.assertFalse(bundle.css_errors)
            self.assertFalse(b"## CSS error message ##" in css, bundle_name)
            self.assertTrue(marker in css, bundle_name)
            self.assertTrue(b"figtree-latin-wght-normal.woff2" in css, bundle_name)
        script = bytes(qweb._get_asset_bundle("web.assets_web", css=False, js=True).js().raw)
        self.assertTrue(b"care_theme.Home" in script)
        self.assertTrue(b"care_theme.home" in script)
        self.assertEqual(self.env.ref("care_theme.action_home").tag, "care_theme.home")


@tagged("post_install", "-at_install", "-standard", "care_theme_browser")
class TestThemeBrowser(HttpCase):
    def test_native_login_options_are_visible(self):
        """Wait for Odoo's account switcher to reveal the form before testing its controls."""
        self.browser_js(
            "/web/login",
            """
            const visible = (el) => el?.getClientRects().length && getComputedStyle(el).visibility === "visible";
            const form = document.querySelector("form.oe_login_form");
            const primary = ["input[name=login]", "input[name=password]", "button[type=submit]"];
            for (const selector of primary) {
                if (!visible(form.querySelector(selector))) {
                    throw new Error("Hidden login control: " + selector);
                }
            }
            if (form.querySelector("input[name=webauthn_response]") && !visible(form.querySelector(".passkey_login_link"))) {
                throw new Error("The passkey action is missing or hidden");
            }
            console.log("test successful");
            """,
            ready="document.querySelector('form.oe_login_form input[name=login]')?.offsetWidth > 0",
        )

    def test_home_opens_first(self):
        """Without an explicit startup action, the user can visit an app and return home."""
        self.env.ref("base.user_admin").sudo().action_id = False
        self.browser_js(
            "/odoo",
            """
            (async () => {
                const find = async (selector) => {
                    for (let i = 0; i < 150; i++) {
                        const el = [...document.querySelectorAll(selector)].find((e) => e.getClientRects().length);
                        if (el) return el;
                        await new Promise((done) => setTimeout(done, 100));
                    }
                    throw new Error("Not found: " + selector);
                };
                (await find(".o_care_home a[data-menu-xmlid='base.menu_administration']")).click();
                await find(".o_menu_sections .o_care_current");
                (await find(".o_care_home_button")).click();
                await find(".o_care_home");
                console.log("test successful");
            })().catch((error) => console.error(error.message));
            """,
            login="admin",
        )
