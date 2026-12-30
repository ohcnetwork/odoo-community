CARE Theme
==========

Install ``care_theme`` on Odoo Community 20 to apply CARE's visual design to sign-in,
the app launcher and the Odoo web client. It depends on ``web``. A CARE server
and service credentials are unnecessary for the theme.

* Open ``/odoo`` without a startup action to see the apps available to your
  Odoo user. Select the CARE logo to return home. Direct links and explicit
  startup actions keep their destinations.
* Search apps and menus with the search button or Ctrl+K. The app switcher
  remains available. Add-ons outside the known groups appear under More.
* The sign-in form, recovery links, passkeys, invitations and multifactor
  authentication follow the authentication modules and settings in Odoo.
  The theme does not create accounts, change access or implement single sign-on.

Upgrade an existing installation of CARE Theme using Odoo's module upgrade
for ``care_theme``. Refresh browser assets after the upgrade. To restore the
standard Odoo appearance, uninstall this module and refresh the browser.
Billing and inventory work independently of the theme.

The bundled Figtree fonts are covered by ``static/fonts/OFL.txt``. The icon
license is in ``static/src/home/icons/LICENSE``.
